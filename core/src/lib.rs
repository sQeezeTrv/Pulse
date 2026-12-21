use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use xcap::{FrameReceiver, Monitor, VideoRecorder, VideoRecorderOptions};

/// Owns a continuous capture session for the primary display.
///
/// The capture backend is kept in Rust. Python only receives completed RGBA
/// frames and is responsible for presenting them in the GUI.
#[pyclass(unsendable)]
struct CaptureSession {
    recorder: VideoRecorder,
    frames: FrameReceiver,
}

#[pymethods]
impl CaptureSession {
    #[new]
    fn new() -> PyResult<Self> {
        let monitors = Monitor::all().map_err(|error| {
            PyRuntimeError::new_err(format!("Cannot enumerate displays: {error}"))
        })?;

        let monitor = monitors
            .iter()
            .find(|monitor| monitor.is_primary().unwrap_or(false))
            .cloned()
            .or_else(|| monitors.first().cloned())
            .ok_or_else(|| PyRuntimeError::new_err("No display was detected"))?;

        let options = VideoRecorderOptions::default()
            .fps(30)
            .channel_capacity(1);

        let (recorder, frames) = monitor
            .video_recorder_with_options(options)
            .map_err(|error| {
                PyRuntimeError::new_err(format!("Cannot create capture session: {error}"))
            })?;

        recorder.start().map_err(|error| {
            PyRuntimeError::new_err(format!("Cannot start desktop capture: {error}"))
        })?;

        Ok(Self { recorder, frames })
    }

    /// Return the newest available frame as (width, height, RGBA bytes).
    /// Returns None when no new frame is ready yet.
    fn next_frame(&self) -> PyResult<Option<(u32, u32, Vec<u8>)>> {
        match self.frames.try_recv() {
            Ok(frame) => {
                if frame.raw.is_empty() {
                    return Err(PyRuntimeError::new_err(
                        "The capture backend returned a non-SDR frame, which this preview does not support yet",
                    ));
                }
                Ok(Some((frame.width, frame.height, frame.raw)))
            }
            Err(std::sync::mpsc::TryRecvError::Empty) => Ok(None),
            Err(std::sync::mpsc::TryRecvError::Disconnected) => {
                Err(PyRuntimeError::new_err("The desktop capture stream disconnected"))
            }
        }
    }

    /// Stop the capture stream and release the backend resources.
    fn stop(&self) -> PyResult<()> {
        self.recorder.stop().map_err(|error| {
            PyRuntimeError::new_err(format!("Cannot stop desktop capture: {error}"))
        })
    }
}

impl Drop for CaptureSession {
    fn drop(&mut self) {
        let _ = self.recorder.stop();
    }
}

#[pymodule]
fn pulse_core(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<CaptureSession>()?;
    Ok(())
}
