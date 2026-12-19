//! Process-wide, thread-safe registry of the screen rectangles currently covered by overlay
//! windows (status capsule, typed-input panel, notes and annotation marks).
//!
//! The GUI thread publishes into it whenever geometry changes; the daemon reads it from any
//! thread through [`overlay_occupied_rects`] (to avoid actuating under the overlay) and
//! [`overlay_capture_mask_rects`] (to mask overlay pixels out of frames sent to the brain while
//! the overlay is made visible to screen recorders).

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, MutexGuard};

use skyfall_proto::RectPx;

/// Rectangles per overlay surface, all in physical virtual-desktop pixels.
#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub(crate) struct Registry {
    pub(crate) capsule: Option<RectPx>,
    pub(crate) panel: Option<RectPx>,
    pub(crate) notes: Vec<RectPx>,
    pub(crate) marks: Vec<RectPx>,
}

impl Registry {
    /// Every non-empty rectangle: capsule, panel, notes, then marks.
    #[must_use]
    pub(crate) fn collect(&self) -> Vec<RectPx> {
        self.capsule
            .iter()
            .chain(self.panel.iter())
            .chain(self.notes.iter())
            .chain(self.marks.iter())
            .copied()
            .filter(|r| r.width > 0 && r.height > 0)
            .collect()
    }
}

static REGISTRY: Mutex<Registry> = Mutex::new(Registry {
    capsule: None,
    panel: None,
    notes: Vec::new(),
    marks: Vec::new(),
});
static CAPTURE_VISIBLE: AtomicBool = AtomicBool::new(false);

fn lock() -> MutexGuard<'static, Registry> {
    // A poisoned registry only ever holds plain rectangles, so recovering is always sound.
    REGISTRY
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

pub(crate) fn set_capsule(rect: Option<RectPx>) {
    lock().capsule = rect;
}

pub(crate) fn set_panel(rect: Option<RectPx>) {
    lock().panel = rect;
}

pub(crate) fn set_notes(rects: Vec<RectPx>) {
    lock().notes = rects;
}

pub(crate) fn set_marks(rects: Vec<RectPx>) {
    lock().marks = rects;
}

/// Current capsule rectangle, if shown (used to open the panel directly below it).
pub(crate) fn capsule_rect() -> Option<RectPx> {
    lock().capsule
}

pub(crate) fn set_capture_visible(visible: bool) {
    CAPTURE_VISIBLE.store(visible, Ordering::Release);
}

/// Physical virtual-desktop rectangles currently covered by overlay windows: the status capsule,
/// the typed-input panel, every visible note and the bounding boxes of annotation marks.
///
/// Thread-safe; cheap enough to call per frame or per input action.
#[must_use]
pub fn overlay_occupied_rects() -> Vec<RectPx> {
    lock().collect()
}

/// `true` while `SetCaptureVisible { visible: true }` is in effect (overlay windows use
/// `WDA_NONE`, so screen captures contain them).
#[must_use]
pub fn overlay_capture_visible() -> bool {
    CAPTURE_VISIBLE.load(Ordering::Acquire)
}

/// Rectangles that must be masked out of frames `SkyFall` sends to its brain: the occupied
/// rectangles while the overlay is visible to screen capture, otherwise none (the windows are
/// already excluded by the compositor).
#[must_use]
pub fn overlay_capture_mask_rects() -> Vec<RectPx> {
    if overlay_capture_visible() {
        overlay_occupied_rects()
    } else {
        Vec::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn collect_lists_every_surface_and_drops_empty_rects() {
        let reg = Registry {
            capsule: Some(RectPx::new(860, 10, 200, 36)),
            panel: Some(RectPx::new(784, 54, 352, 120)),
            notes: vec![RectPx::new(-500, 40, 120, 40), RectPx::new(0, 0, 0, 40)],
            marks: vec![RectPx::new(10, 10, 5, 5)],
        };
        let all = reg.collect();
        assert_eq!(all.len(), 4);
        assert_eq!(all[0], RectPx::new(860, 10, 200, 36));
        assert!(all.contains(&RectPx::new(-500, 40, 120, 40)));
        assert!(!all.iter().any(|r| r.width == 0));
        assert!(Registry::default().collect().is_empty());
    }
}
