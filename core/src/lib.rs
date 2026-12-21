use std::time::Instant;

use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use xcap::{FrameReceiver, Monitor, VideoRecorder, VideoRecorderOptions};

/// Owns a continuous capture session for the primary display.
#[pyclass(unsendable)]
struct CaptureSession {
    recorder: VideoRecorder,
    frames: FrameReceiver,
    started_at: Instant,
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

        let started_at = Instant::now();
        let (recorder, frames) = monitor.video_recorder_with_native_fps(VideoRecorderOptions::default()).map_err(|error| {
            PyRuntimeError::new_err(format!("Cannot create capture session: {error}"))
        })?;

        recorder.start().map_err(|error| {
            PyRuntimeError::new_err(format!("Cannot start desktop capture: {error}"))
        })?;

        Ok(Self {
            recorder,
            frames,
            started_at,
        })
    }

    /// Drain the receiver and return only the newest frame.
    ///
    /// The tuple is (width, height, RGBA bytes, capture timestamp seconds,
    /// estimated frame age seconds). Draining prevents stale frames building
    /// up when the GUI cannot keep pace with the capture source.
    fn next_frame(&self) -> PyResult<Option<(u32, u32, Vec<u8>, f64, f64)>> {
        let mut latest = None;

        loop {
            match self.frames.try_recv() {
                Ok(frame) => latest = Some(frame),
                Err(std::sync::mpsc::TryRecvError::Empty) => break,
                Err(std::sync::mpsc::TryRecvError::Disconnected) => {
                    return Err(PyRuntimeError::new_err(
                        "The desktop capture stream disconnected",
                    ));
                }
            }
        }

        let Some(frame) = latest else {
            return Ok(None);
        };

        if frame.raw.is_empty() {
            return Err(PyRuntimeError::new_err(
                "The capture backend returned a non-SDR frame, which this preview does not support yet",
            ));
        }

        let timestamp = frame.timestamp.as_secs_f64();
        let age = (self.started_at.elapsed().as_secs_f64() - timestamp).max(0.0);

        Ok(Some((
            frame.width,
            frame.height,
            frame.raw,
            timestamp,
            age,
        )))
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
