#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <pythread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define PREVIEW_SLOTS 3
#define SLOT_FREE 0
#define SLOT_WRITING 1
#define SLOT_READY 2
#define SLOT_READING 3
#define MAX_AV_PLANES 8

struct video_data {
    uint8_t *data[MAX_AV_PLANES];
    uint32_t linesize[MAX_AV_PLANES];
    uint64_t timestamp;
};

typedef struct {
    PyObject_HEAD
    PyThread_type_lock lock;
    uint8_t *buffers[PREVIEW_SLOTS];
    uint8_t states[PREVIEW_SLOTS];
    uint64_t sequences[PREVIEW_SLOTS];
    uint64_t timestamps[PREVIEW_SLOTS];
    uint64_t next_sequence;
    uint64_t received_frames;
    uint64_t copied_frames;
    uint64_t dropped_frames;
    uint32_t width;
    uint32_t height;
    uint32_t stride;
    size_t frame_size;
} PreviewBridge;

static void preview_video_callback(void *param, const void *frame_ptr)
{
    struct video_data *frame = (struct video_data *)frame_ptr;
    PreviewBridge *self = (PreviewBridge *)param;
    if (!self || !frame || !frame->data[0])
        return;

    const uint32_t source_stride = frame->linesize[0];
    const size_t row_bytes = (size_t)self->width * 4;
    if (source_stride < row_bytes) {
        PyThread_acquire_lock(self->lock, WAIT_LOCK);
        self->received_frames++;
        self->dropped_frames++;
        PyThread_release_lock(self->lock);
        return;
    }

    PyThread_acquire_lock(self->lock, WAIT_LOCK);
    self->received_frames++;

    int slot = -1;
    for (int i = 0; i < PREVIEW_SLOTS; i++) {
        if (self->states[i] == SLOT_FREE) {
            slot = i;
            break;
        }
    }

    if (slot < 0) {
        uint64_t oldest_sequence = UINT64_MAX;
        for (int i = 0; i < PREVIEW_SLOTS; i++) {
            if (self->states[i] == SLOT_READY &&
                self->sequences[i] < oldest_sequence) {
                oldest_sequence = self->sequences[i];
                slot = i;
            }
        }
        if (slot >= 0)
            self->dropped_frames++;
    }

    if (slot < 0) {
        self->dropped_frames++;
        PyThread_release_lock(self->lock);
        return;
    }

    self->states[slot] = SLOT_WRITING;
    PyThread_release_lock(self->lock);

    /* Copy into a preallocated slot without acquiring the Python GIL. */
    for (uint32_t y = 0; y < self->height; y++) {
        memcpy(self->buffers[slot] + (size_t)y * self->stride,
               frame->data[0] + (size_t)y * source_stride,
               row_bytes);
    }

    PyThread_acquire_lock(self->lock, WAIT_LOCK);
    self->timestamps[slot] = frame->timestamp;
    self->sequences[slot] = ++self->next_sequence;
    self->states[slot] = SLOT_READY;
    self->copied_frames++;
    PyThread_release_lock(self->lock);
}

static int preview_bridge_init(PreviewBridge *self, PyObject *args, PyObject *kwargs)
{
    static char *keywords[] = {"width", "height", NULL};
    unsigned int width = 0;
    unsigned int height = 0;

    if (!PyArg_ParseTupleAndKeywords(args, kwargs, "II", keywords, &width, &height))
        return -1;
    if (width == 0 || height == 0 || width > UINT32_MAX / 4) {
        PyErr_SetString(PyExc_ValueError, "Invalid preview dimensions");
        return -1;
    }

    self->width = width;
    self->height = height;
    self->stride = width * 4;
    if ((size_t)height > (size_t)PY_SSIZE_T_MAX / self->stride) {
        PyErr_SetString(PyExc_OverflowError, "Preview frame is too large");
        return -1;
    }
    self->frame_size = (size_t)self->stride * height;
    if (self->frame_size > (size_t)PY_SSIZE_T_MAX) {
        PyErr_SetString(PyExc_OverflowError, "Preview frame is too large");
        return -1;
    }

    self->lock = PyThread_allocate_lock();
    if (!self->lock) {
        PyErr_SetString(PyExc_RuntimeError, "Could not allocate preview bridge lock");
        return -1;
    }

    for (int i = 0; i < PREVIEW_SLOTS; i++) {
        self->buffers[i] = (uint8_t *)malloc(self->frame_size);
        if (!self->buffers[i]) {
            for (int j = 0; j < PREVIEW_SLOTS; j++) {
                free(self->buffers[j]);
                self->buffers[j] = NULL;
            }
            PyThread_free_lock(self->lock);
            self->lock = NULL;
            PyErr_NoMemory();
            return -1;
        }
        self->states[i] = SLOT_FREE;
    }
    return 0;
}

static void preview_bridge_dealloc(PreviewBridge *self)
{
    for (int i = 0; i < PREVIEW_SLOTS; i++) {
        free(self->buffers[i]);
        self->buffers[i] = NULL;
    }
    if (self->lock) {
        PyThread_free_lock(self->lock);
        self->lock = NULL;
    }
    Py_TYPE(self)->tp_free((PyObject *)self);
}

static PyObject *preview_bridge_callback_address(PreviewBridge *self, PyObject *Py_UNUSED(ignored))
{
    return PyLong_FromVoidPtr((void *)preview_video_callback);
}

static PyObject *preview_bridge_param_address(PreviewBridge *self, PyObject *Py_UNUSED(ignored))
{
    return PyLong_FromVoidPtr((void *)self);
}

static PyObject *preview_bridge_take_latest(PreviewBridge *self, PyObject *Py_UNUSED(ignored))
{
    PyThread_acquire_lock(self->lock, WAIT_LOCK);

    int newest = -1;
    uint64_t newest_sequence = 0;
    for (int i = 0; i < PREVIEW_SLOTS; i++) {
        if (self->states[i] == SLOT_READY &&
            (newest < 0 || self->sequences[i] > newest_sequence)) {
            newest = i;
            newest_sequence = self->sequences[i];
        }
    }

    if (newest < 0) {
        PyThread_release_lock(self->lock);
        Py_RETURN_NONE;
    }

    self->states[newest] = SLOT_READING;
    const uint64_t timestamp = self->timestamps[newest];

    /* Older ready frames are stale: free them instead of building a queue. */
    for (int i = 0; i < PREVIEW_SLOTS; i++) {
        if (i != newest && self->states[i] == SLOT_READY) {
            self->states[i] = SLOT_FREE;
            self->dropped_frames++;
        }
    }
    PyThread_release_lock(self->lock);

    PyObject *payload = PyBytes_FromStringAndSize(
        (const char *)self->buffers[newest], (Py_ssize_t)self->frame_size);

    PyThread_acquire_lock(self->lock, WAIT_LOCK);
    self->states[newest] = SLOT_FREE;
    PyThread_release_lock(self->lock);

    if (!payload)
        return NULL;

    return Py_BuildValue("(NiiiK)", payload, (int)self->stride,
                         (int)self->width, (int)self->height,
                         (unsigned long long)timestamp);
}

static PyObject *preview_bridge_stats(PreviewBridge *self, PyObject *Py_UNUSED(ignored))
{
    PyThread_acquire_lock(self->lock, WAIT_LOCK);
    const uint64_t received = self->received_frames;
    const uint64_t copied = self->copied_frames;
    const uint64_t dropped = self->dropped_frames;
    PyThread_release_lock(self->lock);

    return Py_BuildValue("(KKK)", (unsigned long long)received,
                         (unsigned long long)copied,
                         (unsigned long long)dropped);
}

static PyMethodDef preview_bridge_methods[] = {
    {"callback_address", (PyCFunction)preview_bridge_callback_address, METH_NOARGS,
     "Return the address of the native libobs callback."},
    {"param_address", (PyCFunction)preview_bridge_param_address, METH_NOARGS,
     "Return this bridge instance as the callback parameter."},
    {"take_latest", (PyCFunction)preview_bridge_take_latest, METH_NOARGS,
     "Copy the newest available frame into Python bytes, or return None."},
    {"stats", (PyCFunction)preview_bridge_stats, METH_NOARGS,
     "Return received, copied, and dropped frame counters."},
    {NULL, NULL, 0, NULL}
};

static PyTypeObject PreviewBridgeType = {
    PyVarObject_HEAD_INIT(NULL, 0)
};

static struct PyModuleDef preview_bridge_module = {
    PyModuleDef_HEAD_INIT,
    "_preview_bridge",
    "Native, GIL-free video callback bridge for Pulse preview.",
    -1,
    NULL
};

PyMODINIT_FUNC PyInit__preview_bridge(void)
{
    PreviewBridgeType.tp_name = "pulse._preview_bridge.PreviewBridge";
    PreviewBridgeType.tp_basicsize = sizeof(PreviewBridge);
    PreviewBridgeType.tp_flags = Py_TPFLAGS_DEFAULT;
    PreviewBridgeType.tp_new = PyType_GenericNew;
    PreviewBridgeType.tp_init = (initproc)preview_bridge_init;
    PreviewBridgeType.tp_dealloc = (destructor)preview_bridge_dealloc;
    PreviewBridgeType.tp_methods = preview_bridge_methods;

    if (PyType_Ready(&PreviewBridgeType) < 0)
        return NULL;

    PyObject *module = PyModule_Create(&preview_bridge_module);
    if (!module)
        return NULL;

    Py_INCREF(&PreviewBridgeType);
    if (PyModule_AddObject(module, "PreviewBridge", (PyObject *)&PreviewBridgeType) < 0) {
        Py_DECREF(&PreviewBridgeType);
        Py_DECREF(module);
        return NULL;
    }
    return module;
}
