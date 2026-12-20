//! What the window shows: a sidebar and four pages, drawn each frame in DIPs.
//!
//! Drawing is immediate-mode: [`View::paint`] draws the current page and returns the
//! interactive areas ([`Hit`]s) it drew, in reading order. The window uses them for hover,
//! clicks and keyboard focus, so what is drawn and what responds can never drift apart.
//!
//! Drawing code is long, linear and coordinate-heavy (`x`, `y`, `w`, `r`), so the lints about
//! function length, argument count and short names are allowed for this module only.
#![allow(
    clippy::too_many_lines,
    clippy::too_many_arguments,
    clippy::many_single_char_names
)]

use std::time::{Duration, Instant};

use crate::activity::{Row, RowKind};
use crate::agent::AgentState;
use crate::checks::{CheckKind, CheckState};
use crate::gfx::{Canvas, Gfx, Rect, TextStyle, REGULAR, SEMIBOLD};
use crate::settings::{AppPrefs, ConfirmMode, Settings};
use crate::theme::{Palette, AMBER, BLUE, CYAN, TILE_CYAN};
use windows::Win32::Graphics::DirectWrite::DWRITE_FONT_WEIGHT;

const BOLD: DWRITE_FONT_WEIGHT = DWRITE_FONT_WEIGHT(700);
/// Sidebar width.
pub const NAV_W: f32 = 232.0;
const MAIN_PAD_X: f32 = 28.0;
const MAIN_TOP: f32 = 28.0;
const CONTENT_MAX_W: f32 = 720.0;
const CARD_R: f32 = 10.0;
const ROW_PAD: f32 = 16.0;
const ROW_H: f32 = 64.0;
const ACT_ROW_H: f32 = 38.0;
const SWITCH: (f32, f32) = (42.0, 24.0);
const ANIM: Duration = Duration::from_millis(180);
const PULSE: Duration = Duration::from_millis(1600);
/// Where "Get a key" goes.
pub const KEY_URL: &str = "https://aistudio.google.com/apikey";

/// The pages.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Page {
    /// Start, stop and recent activity.
    Home,
    /// First-run checks and the Gemini key.
    Setup,
    /// The settings.
    Settings,
    /// Version and files.
    About,
}

impl Page {
    const ALL: [Self; 4] = [Self::Home, Self::Setup, Self::Settings, Self::About];
    const fn index(self) -> usize {
        match self {
            Self::Home => 0,
            Self::Setup => 1,
            Self::Settings => 2,
            Self::About => 3,
        }
    }
    const fn label(self) -> &'static str {
        match self {
            Self::Home => "Home",
            Self::Setup => "Setup",
            Self::Settings => "Settings",
            Self::About => "About",
        }
    }
}

/// Everything a click or key can do.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Action {
    /// Go to a page.
    Nav(Page),
    /// Start SkyFall.
    Start,
    /// Stop SkyFall.
    Stop,
    /// Listen or pause.
    ToggleListen,
    /// Run one setup check on what is saved.
    RunCheck(CheckKind),
    /// Focus the key field.
    KeyField,
    /// Save the typed key and check it (or check the saved key).
    SaveKey,
    /// Open the page where a Gemini key is made.
    GetKey,
    /// Start SkyFall from the end of setup.
    StartFromSetup,
    /// Microphone on/off.
    ToggleMic,
    /// Speak replies aloud.
    ToggleVoice,
    /// Choose how risky actions are confirmed.
    Confirm(ConfirmMode),
    /// Countdown one second shorter.
    CountdownLess,
    /// Countdown one second longer.
    CountdownMore,
    /// Watch only.
    ToggleWatch,
    /// Start with Windows.
    ToggleStartup,
    /// Listen as soon as SkyFall starts.
    ToggleListenOnStart,
    /// Notes visible to screen recorders.
    ToggleRecorders,
    /// Restart SkyFall so changed settings apply.
    Restart,
    /// Open the SkyFall folder.
    OpenFolder,
    /// Download and install the newer version.
    Update,
}

/// An interactive area drawn this frame.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Hit {
    /// Where it responds to the pointer.
    pub rect: Rect,
    /// Where its keyboard focus ring goes, and the ring's corner radius.
    pub ring: (Rect, f32),
    /// What it does.
    pub action: Action,
    /// Disabled areas draw dimmed and do nothing.
    pub enabled: bool,
    /// Shows a link (hand) cursor.
    pub link: bool,
}

/// Everything the page needs to know, gathered by the window before each frame.
#[derive(Debug, Clone)]
pub struct Data {
    /// Colours.
    pub pal: Palette,
    /// Agent state.
    pub state: AgentState,
    /// Why the last run failed, if it did.
    pub last_error: String,
    /// When the current run started.
    pub started_at: Option<Instant>,
    /// The last run ended because someone pressed Esc twice.
    pub stopped_by_esc: bool,
    /// Newest activity first (only as many as can show).
    pub rows: Vec<Row>,
    /// Problems not yet looked at.
    pub unseen_problems: usize,
    /// Setup checks, in [`CheckKind::ALL`] order.
    pub checks: [CheckState; 3],
    /// A newer version, or an update in progress.
    pub update: crate::update::UpdateState,
    /// Last four characters of the saved key.
    pub key_tail: Option<String>,
    /// Current settings.
    pub settings: Settings,
    /// App preferences.
    pub prefs: AppPrefs,
    /// Start with Windows is on.
    pub startup: bool,
    /// Settings changed since the running agent started.
    pub restart_needed: bool,
    /// A problem saving settings or starting, to show in plain words.
    pub notice: Option<String>,
}

impl Data {
    fn check(&self, kind: CheckKind) -> &CheckState {
        let i = CheckKind::ALL.iter().position(|k| *k == kind).unwrap_or(0);
        &self.checks[i]
    }
}

/// View state that survives between frames.
#[derive(Debug)]
pub struct View {
    /// Current page.
    pub page: Page,
    /// Area under the pointer.
    pub hover: Option<Action>,
    /// Area being pressed.
    pub pressed: Option<Action>,
    /// Keyboard focus.
    pub focus: Option<Action>,
    /// Draw the focus ring (after keyboard use only).
    pub focus_visible: bool,
    /// Scroll offset of each page.
    pub scroll: [f32; 4],
    /// Scrollable height of the current page's content beyond the window.
    pub max_scroll: f32,
    /// What is typed in the key field (never drawn in clear).
    pub key_text: String,
    switch_anim: Option<(Action, Instant)>,
    seg_anim: Option<Instant>,
    epoch: Instant,
}

impl Default for View {
    fn default() -> Self {
        Self {
            page: Page::Home,
            hover: None,
            pressed: None,
            focus: None,
            focus_visible: false,
            scroll: [0.0; 4],
            max_scroll: 0.0,
            key_text: String::new(),
            switch_anim: None,
            seg_anim: None,
            epoch: Instant::now(),
        }
    }
}

fn ease_out(t: f32) -> f32 {
    1.0 - (1.0 - t.clamp(0.0, 1.0)).powi(3)
}

fn inside(r: Rect, p: (f32, f32)) -> bool {
    p.0 >= r.0 && p.0 < r.2 && p.1 >= r.1 && p.1 < r.3
}

fn inflate(r: Rect, d: f32) -> Rect {
    (r.0 - d, r.1 - d, r.2 + d, r.3 + d)
}

/// Mix `a` toward `b` by `t` (both `0xRRGGBB`).
fn mix(a: u32, b: u32, t: f32) -> u32 {
    let ch = |c: u32, s: u32| ((c >> s) & 0xFF) as f32;
    let m = |s: u32| ((ch(a, s) + (ch(b, s) - ch(a, s)) * t.clamp(0.0, 1.0)).round() as u32) << s;
    m(16) | m(8) | m(0)
}

/// Format seconds of uptime the way the status line says it.
#[must_use]
pub fn uptime_text(elapsed: Duration) -> String {
    let mins = elapsed.as_secs() / 60;
    match mins {
        0 => "Running for less than a minute.".into(),
        1 => "Running for 1 min.".into(),
        m if m < 120 => format!("Running for {m} min."),
        m => format!("Running for {} h {} min.", m / 60, m % 60),
    }
}

/// Mask a key for display: dots, capped so a long paste stays inside the field.
#[must_use]
pub fn masked(key: &str) -> String {
    "\u{2022}".repeat(key.chars().count().min(48))
}

struct Ctx<'a, 'b> {
    gfx: &'a Gfx,
    c: &'a Canvas<'b>,
    pal: Palette,
    hits: Vec<Hit>,
    clip: Rect,
}

impl Ctx<'_, '_> {
    /// Draw one line or a paragraph; returns its height.
    fn text(&self, s: &str, style: TextStyle, pos: (f32, f32), w: f32, rgb: u32) -> f32 {
        let Some(layout) = self.gfx.layout(s, style, w) else {
            return 0.0;
        };
        self.c.text(&layout, pos, rgb, 1.0);
        Gfx::measure(&layout).1
    }

    fn title(&self, s: &str, pos: (f32, f32), w: f32) {
        if let Some(layout) = self.gfx.display_layout(s, TextStyle::line(28.0, BOLD), w) {
            self.c.text(&layout, pos, self.pal.text, 1.0);
        }
    }

    fn hit(&mut self, rect: Rect, ring: (Rect, f32), action: Action, enabled: bool, link: bool) {
        let visible = rect.3 > self.clip.1 && rect.1 < self.clip.3;
        if visible {
            self.hits.push(Hit {
                rect,
                ring,
                action,
                enabled,
                link,
            });
        }
    }

    /// A card with Apple-style soft depth in light mode, a hairline in dark mode.
    fn card(&self, r: Rect) {
        if self.pal.dark {
            self.c.fill_rrect(r, CARD_R, self.pal.card, 1.0);
            self.c.stroke_rrect(r, CARD_R, 1.0, self.pal.line, 1.0);
        } else {
            self.c
                .fill_rrect((r.0, r.1 + 2.0, r.2, r.3 + 3.0), CARD_R + 1.0, 0, 0.025);
            self.c
                .fill_rrect((r.0, r.1 + 1.0, r.2, r.3 + 1.0), CARD_R, 0, 0.05);
            self.c.fill_rrect(r, CARD_R, self.pal.card, 1.0);
        }
    }

    /// Separator inset to the text, as in grouped lists.
    fn separator(&self, x0: f32, x1: f32, y: f32) {
        self.c.hline(x0, x1, y.floor(), self.pal.line, 1.0);
    }

    fn section(&self, s: &str, x: f32, y: f32, w: f32) -> f32 {
        self.text(
            s,
            TextStyle::line(12.0, SEMIBOLD),
            (x + ROW_PAD, y),
            w,
            self.pal.sub,
        );
        y + 22.0
    }
}

impl View {
    /// Is an animation running that needs another frame soon?
    #[must_use]
    pub fn animating(&self, data: &Data) -> bool {
        let now = Instant::now();
        let short = |t: Option<Instant>| t.is_some_and(|t| now.duration_since(t) < ANIM);
        short(self.switch_anim.map(|a| a.1))
            || short(self.seg_anim)
            || matches!(
                data.state,
                AgentState::Listening | AgentState::Starting | AgentState::Stopping
            )
            || data.checks.iter().any(|c| *c == CheckState::Running)
            || (self.page == Page::Setup && self.focus == Some(Action::KeyField))
    }

    /// Start the knob animation for a switch that just flipped.
    pub fn flipped(&mut self, action: Action) {
        self.switch_anim = Some((action, Instant::now()));
    }

    /// Start the thumb animation of the segmented control.
    pub fn segment_moved(&mut self) {
        self.seg_anim = Some(Instant::now());
    }

    /// Hit under `p`.
    #[must_use]
    pub fn hit_at(hits: &[Hit], p: (f32, f32)) -> Option<Hit> {
        hits.iter().rev().find(|h| inside(h.rect, p)).copied()
    }

    /// Draw everything into `c` for a client area of `size` DIPs.
    pub fn paint(&mut self, gfx: &Gfx, c: &Canvas<'_>, size: (f32, f32), data: &Data) -> Vec<Hit> {
        let pal = data.pal;
        let mut cx = Ctx {
            gfx,
            c,
            pal,
            hits: Vec::new(),
            clip: (0.0, 0.0, size.0, size.1),
        };
        self.sidebar(&mut cx, size, data);

        let main = (NAV_W, 0.0, size.0, size.1);
        cx.clip = main;
        let w = (size.0 - NAV_W - 2.0 * MAIN_PAD_X).clamp(200.0, CONTENT_MAX_W);
        let x = NAV_W + MAIN_PAD_X;
        let scroll = self.scroll[self.page.index()];
        c.push_clip(main);
        let top = MAIN_TOP - scroll;
        let bottom = match self.page {
            Page::Home => self.home(&mut cx, x, top, w, data),
            Page::Setup => self.setup(&mut cx, x, top, w, data),
            Page::Settings => self.settings_page(&mut cx, x, top, w, data),
            Page::About => Self::about(&mut cx, x, top, w),
        };
        self.max_scroll = (bottom + scroll + 28.0 - size.1).max(0.0);
        if self.max_scroll > 0.0 {
            // Thin overlay scroll indicator, as on macOS: shows there is more and where you are.
            let track = size.1 - 16.0;
            let bar = (track * size.1 / (size.1 + self.max_scroll)).max(32.0);
            let top = 8.0 + (track - bar) * (scroll / self.max_scroll).clamp(0.0, 1.0);
            c.fill_rrect(
                (size.0 - 9.0, top, size.0 - 4.0, top + bar),
                2.5,
                pal.sub,
                0.45,
            );
        }
        self.draw_focus(&cx);
        c.pop_clip();
        cx.hits
    }

    fn draw_focus(&self, cx: &Ctx<'_, '_>) {
        if !self.focus_visible {
            return;
        }
        if let Some(h) = cx.hits.iter().find(|h| Some(h.action) == self.focus) {
            let (r, radius) = h.ring;
            cx.c.stroke_rrect(inflate(r, 3.0), radius + 3.0, 2.0, BLUE, 1.0);
        }
    }

    fn wash(&self, action: Action) -> f32 {
        if self.pressed == Some(action) {
            2.0
        } else if self.hover == Some(action) {
            1.0
        } else {
            0.0
        }
    }

    // ---------------------------------------------------------------- sidebar

    fn sidebar(&self, cx: &mut Ctx<'_, '_>, size: (f32, f32), data: &Data) {
        let pal = cx.pal;
        cx.c.fill_rect((0.0, 0.0, NAV_W, size.1), pal.side, 1.0);
        cx.c.fill_rect((NAV_W - 1.0, 0.0, NAV_W, size.1), pal.line, 1.0);
        let dot = match data.state {
            AgentState::Listening | AgentState::Idle | AgentState::Starting => BLUE,
            AgentState::Crashed => AMBER,
            AgentState::Stopped | AgentState::Stopping => pal.faint,
        };
        cx.c.fill_circle((26.0, 33.0), 9.0, dot, 0.22);
        cx.c.fill_circle((26.0, 33.0), 6.0, dot, 1.0);
        cx.text(
            "SkyFall",
            TextStyle::line(15.0, SEMIBOLD),
            (42.0, 22.0),
            160.0,
            pal.text,
        );

        let mut y = 64.0;
        for page in Page::ALL {
            if page == Page::About {
                y = size.1 - 18.0 - 36.0;
            }
            let r = (10.0, y, NAV_W - 10.0, y + 36.0);
            let on = self.page == page;
            if on {
                cx.c.fill_rrect(r, 8.0, BLUE, if pal.dark { 0.26 } else { 0.16 });
            } else {
                let wash = self.wash(Action::Nav(page));
                if wash > 0.0 {
                    cx.c.fill_rrect(r, 8.0, pal.wash, pal.wash_alpha * wash);
                }
            }
            let tile = match page {
                Page::Home => BLUE,
                Page::Setup => TILE_CYAN,
                Page::Settings | Page::About => pal.tile_grey,
            };
            let t = (20.0, y + 7.0, 42.0, y + 29.0);
            cx.c.fill_rrect(t, 6.0, tile, 1.0);
            nav_glyph(cx.c, page, (t.0 + 3.0, t.1 + 3.0), tile);
            let weight = if on { SEMIBOLD } else { REGULAR };
            cx.text(
                page.label(),
                TextStyle::line(14.0, weight),
                (52.0, y + 8.0),
                140.0,
                pal.text,
            );
            let badge = match page {
                Page::Setup => data.key_tail.is_none(),
                Page::Home => data.unseen_problems > 0 && self.page != Page::Home,
                _ => false,
            };
            if badge {
                cx.c.fill_circle((NAV_W - 28.0, y + 18.0), 4.0, AMBER, 1.0);
            }
            cx.hit(r, (r, 8.0), Action::Nav(page), true, false);
            y += 40.0;
        }
    }

    // ---------------------------------------------------------------- controls

    fn button(
        &self,
        cx: &mut Ctx<'_, '_>,
        label: &str,
        right: f32,
        y: f32,
        primary: bool,
        action: Action,
        enabled: bool,
    ) -> f32 {
        let style = TextStyle::centered(13.0, SEMIBOLD);
        let w = cx.gfx.text_width(label, style) + 30.0;
        let r = (right - w, y, right, y + 32.0);
        let pal = cx.pal;
        let wash = if enabled { self.wash(action) } else { 0.0 };
        let alpha = if enabled { 1.0 } else { 0.45 };
        if primary {
            if !pal.dark {
                cx.c.fill_rrect((r.0, r.1 + 1.0, r.2, r.3 + 1.0), 8.0, 0, 0.12 * alpha);
            }
            let fill = if wash > 0.0 {
                pal.primary_hot
            } else {
                pal.primary
            };
            cx.c.fill_rrect(r, 8.0, fill, alpha);
            text_in(cx, label, style, r, pal.on_primary, alpha);
        } else {
            if !pal.dark {
                cx.c.fill_rrect((r.0, r.1 + 1.0, r.2, r.3 + 1.0), 8.0, 0, 0.06 * alpha);
            }
            cx.c.fill_rrect(r, 8.0, pal.card, 1.0);
            if wash > 0.0 {
                cx.c.fill_rrect(r, 8.0, pal.wash, pal.wash_alpha * wash);
            }
            cx.c.stroke_rrect(r, 8.0, 1.0, pal.line, 1.0);
            text_in(cx, label, style, r, pal.text, alpha);
        }
        cx.hit(r, (r, 8.0), action, enabled, false);
        r.0
    }

    fn switch(
        &self,
        cx: &Ctx<'_, '_>,
        x: f32,
        y: f32,
        on: bool,
        action: Action,
        enabled: bool,
    ) -> Rect {
        let pal = cx.pal;
        let r = (x, y, x + SWITCH.0, y + SWITCH.1);
        let t = match self.switch_anim {
            Some((a, at)) if a == action => {
                ease_out(at.elapsed().as_secs_f32() / ANIM.as_secs_f32())
            }
            _ => 1.0,
        };
        let pos = if on { t } else { 1.0 - t };
        let alpha = if enabled { 1.0 } else { 0.4 };
        cx.c.fill_rrect(r, 12.0, mix(pal.track, BLUE, pos), alpha);
        let kx = x + 12.0 + (SWITCH.0 - 24.0) * pos;
        let ky = y + 12.0;
        cx.c.fill_circle((kx, ky + 1.0), 10.5, 0, 0.14 * alpha);
        cx.c.fill_circle((kx, ky), 10.0, 0x00FF_FFFF, 1.0);
        r
    }

    /// A settings row: title, optional one-line explanation; returns the row's bottom.
    fn row_text(
        cx: &Ctx<'_, '_>,
        title: &str,
        sub: Option<&str>,
        x: f32,
        y: f32,
        w: f32,
        h: f32,
        enabled: bool,
    ) {
        let pal = cx.pal;
        let (t, s) = if enabled {
            (pal.text, pal.sub)
        } else {
            (pal.faint, pal.faint)
        };
        match sub {
            Some(sub) => {
                let top = y + (h - 38.0) / 2.0;
                cx.text(title, TextStyle::line(14.0, REGULAR), (x, top), w, t);
                cx.text(sub, TextStyle::line(12.0, REGULAR), (x, top + 21.0), w, s);
            }
            None => {
                cx.text(
                    title,
                    TextStyle::line(14.0, REGULAR),
                    (x, y + (h - 19.0) / 2.0),
                    w,
                    t,
                );
            }
        }
    }

    fn switch_row(
        &self,
        cx: &mut Ctx<'_, '_>,
        card: (f32, f32),
        y: f32,
        title: &str,
        sub: &str,
        on: bool,
        action: Action,
    ) -> f32 {
        let (x, w) = card;
        let r = (x, y, x + w, y + ROW_H);
        if self.wash(action) > 0.0 {
            cx.c.fill_rect(r, cx.pal.wash, cx.pal.wash_alpha * 0.6);
        }
        Self::row_text(
            cx,
            title,
            Some(sub),
            x + ROW_PAD,
            y,
            w - 2.0 * ROW_PAD - SWITCH.0 - 16.0,
            ROW_H,
            true,
        );
        let sw = self.switch(
            cx,
            x + w - ROW_PAD - SWITCH.0,
            y + (ROW_H - SWITCH.1) / 2.0,
            on,
            action,
            true,
        );
        cx.hit(r, (sw, 12.0), action, true, false);
        y + ROW_H
    }

    // ---------------------------------------------------------------- pages

    fn home(&self, cx: &mut Ctx<'_, '_>, x: f32, mut y: f32, w: f32, data: &Data) -> f32 {
        let pal = cx.pal;
        cx.title("Home", (x, y), w);
        y += 40.0;
        y += cx.text(
            "SkyFall works on your screen. This window starts it and keeps track of what it did.",
            TextStyle::para(14.0, REGULAR),
            (x, y),
            w,
            pal.sub,
        );
        y += 18.0;
        y = Self::update_line(cx, x, y, w, &data.update);

        // Status card.
        let card = (x, y, x + w, y + 84.0);
        cx.card(card);
        let has_key = data.key_tail.is_some();
        let (title, sub, orb): (&str, String, u32) = match data.state {
            AgentState::Stopped if !has_key => (
                "Not set up",
                "Add a Gemini key in Setup to start.".into(),
                pal.faint,
            ),
            AgentState::Stopped => (
                "Not running",
                data.notice.clone().unwrap_or_else(|| {
                    if data.stopped_by_esc {
                        "Turned off with Esc Esc. Press Ctrl+Space or Start to turn it back on."
                            .into()
                    } else {
                        "Press Start or Ctrl+Space. The status dot appears at the top of your screen."
                            .into()
                    }
                }),
                pal.faint,
            ),
            AgentState::Starting => (
                "Starting",
                "Connecting to Gemini and the screen helper.".into(),
                CYAN,
            ),
            AgentState::Idle => (
                "Ready",
                format!(
                    "Press Ctrl+Space or Listen to give it a task. {}",
                    data.started_at
                        .map(|t| uptime_text(t.elapsed()))
                        .unwrap_or_default()
                ),
                BLUE,
            ),
            AgentState::Listening => (
                "Listening",
                format!(
                    "Say what you need. {}",
                    data.started_at
                        .map(|t| uptime_text(t.elapsed()))
                        .unwrap_or_default()
                ),
                BLUE,
            ),
            AgentState::Stopping => (
                "Stopping",
                "Closing SkyFall and its screen helper.".into(),
                pal.faint,
            ),
            AgentState::Crashed => (
                "SkyFall stopped",
                if data.last_error.is_empty() {
                    "It closed unexpectedly. Start it again.".into()
                } else {
                    data.last_error.clone()
                },
                AMBER,
            ),
        };
        let oc = (card.0 + 30.0, card.1 + 42.0);
        if matches!(
            data.state,
            AgentState::Listening | AgentState::Starting | AgentState::Stopping
        ) {
            let period = PULSE.as_secs_f32();
            let t = (self.epoch.elapsed().as_secs_f32() % period) / period;
            cx.c.fill_circle(oc, 7.0 + 9.0 * ease_out(t), orb, 0.28 * (1.0 - t));
        } else if orb != pal.faint {
            cx.c.fill_circle(oc, 12.0, orb, 0.16);
        }
        if orb == pal.faint {
            cx.c.stroke_circle(oc, 6.0, 2.0, pal.sub, 1.0);
        } else {
            cx.c.fill_circle(oc, 7.0, orb, 1.0);
        }

        // Buttons, right to left.
        let by = card.1 + 26.0;
        let mut left = card.2 - 20.0;
        match data.state {
            AgentState::Stopped | AgentState::Crashed if !has_key => {
                left = self.button(
                    cx,
                    "Open Setup",
                    left,
                    by,
                    true,
                    Action::Nav(Page::Setup),
                    true,
                );
            }
            AgentState::Stopped => {
                left = self.button(cx, "Start", left, by, true, Action::Start, true);
            }
            AgentState::Crashed => {
                left = self.button(cx, "Start again", left, by, true, Action::Start, true);
            }
            AgentState::Starting => {
                left = self.button(cx, "Stop", left, by, true, Action::Stop, true);
            }
            AgentState::Idle | AgentState::Listening => {
                left = self.button(cx, "Stop", left, by, true, Action::Stop, true);
                let l = if data.state == AgentState::Listening {
                    "Pause listening"
                } else {
                    "Listen"
                };
                left = self.button(cx, l, left - 8.0, by, false, Action::ToggleListen, true);
            }
            AgentState::Stopping => {
                left = self.button(cx, "Stop", left, by, true, Action::Stop, false);
            }
        }
        let tw = (left - 16.0 - (card.0 + 54.0)).max(60.0);
        cx.text(
            title,
            TextStyle::line(20.0, SEMIBOLD),
            (card.0 + 54.0, card.1 + 16.0),
            tw,
            pal.text,
        );
        cx.text(
            &sub,
            TextStyle::line(13.0, REGULAR),
            (card.0 + 54.0, card.1 + 46.0),
            tw,
            pal.sub,
        );
        y = card.3 + 12.0;

        // Shortcut hints.
        let mut hx = x;
        for (keys, what) in [
            (&["Ctrl", "Space"][..], "listen or pause"),
            (&["Esc", "Esc"][..], "turn SkyFall off"),
        ] {
            for k in keys {
                let kw = cx.gfx.text_width(k, TextStyle::centered(11.0, SEMIBOLD)) + 12.0;
                let kr = (hx, y, hx + kw, y + 20.0);
                cx.c.fill_rrect(kr, 4.0, pal.card, 1.0);
                cx.c.stroke_rrect(kr, 4.0, 1.0, pal.line, 1.0);
                text_in(
                    cx,
                    k,
                    TextStyle::centered(11.0, SEMIBOLD),
                    kr,
                    pal.text,
                    1.0,
                );
                hx += kw + 4.0;
            }
            hx += 2.0;
            let ww = cx.gfx.text_width(what, TextStyle::line(12.0, REGULAR));
            cx.text(
                what,
                TextStyle::line(12.0, REGULAR),
                (hx, y + 2.0),
                ww + 4.0,
                pal.sub,
            );
            hx += ww + 24.0;
        }
        y += 40.0;

        // Recent activity.
        cx.text(
            "Recent activity",
            TextStyle::line(12.0, SEMIBOLD),
            (x + ROW_PAD, y),
            w,
            pal.sub,
        );
        if data.unseen_problems > 0 {
            let label = if data.unseen_problems == 1 {
                "1 needs a look".to_owned()
            } else {
                format!("{} need a look", data.unseen_problems)
            };
            let lw = cx.gfx.text_width(&label, TextStyle::line(12.0, REGULAR));
            cx.text(
                &label,
                TextStyle::line(12.0, REGULAR),
                (x + w - lw - 2.0, y),
                lw + 4.0,
                pal.text,
            );
            cx.c.fill_circle((x + w - lw - 12.0, y + 8.5), 4.0, AMBER, 1.0);
        }
        y += 22.0;
        if data.rows.is_empty() {
            let r = (x, y, x + w, y + 64.0);
            cx.card(r);
            let msg = if data.state == AgentState::Stopped {
                "Nothing yet. What SkyFall does will be listed here."
            } else {
                "Waiting for your first request."
            };
            cx.text(
                msg,
                TextStyle::line(13.0, REGULAR),
                (x + ROW_PAD, y + 22.0),
                w - 32.0,
                pal.sub,
            );
            return r.3;
        }
        let rows: Vec<&Row> = data.rows.iter().take(60).collect();
        let r = (x, y, x + w, y + ACT_ROW_H * rows.len() as f32);
        cx.card(r);
        for (i, row) in rows.iter().enumerate() {
            let ry = y + ACT_ROW_H * i as f32;
            if i > 0 {
                cx.separator(x + ROW_PAD, x + w, ry);
            }
            let ty = ry + 10.0;
            cx.text(
                &row.time,
                TextStyle::line(13.0, REGULAR),
                (x + ROW_PAD, ty),
                64.0,
                pal.sub,
            );
            let mut lx = x + ROW_PAD + 76.0;
            if row.kind == RowKind::Problem {
                cx.c.fill_circle((lx + 3.0, ty + 9.0), 3.0, AMBER, 1.0);
                lx += 12.0;
            }
            cx.text(
                &row.label,
                TextStyle::line(13.0, SEMIBOLD),
                (lx, ty),
                84.0,
                pal.text,
            );
            let tx = x + ROW_PAD + 176.0;
            cx.text(
                &row.text,
                TextStyle::line(13.0, REGULAR),
                (tx, ty),
                x + w - ROW_PAD - tx,
                pal.text,
            );
        }
        r.3
    }

    fn setup(&self, cx: &mut Ctx<'_, '_>, x: f32, mut y: f32, w: f32, data: &Data) -> f32 {
        let pal = cx.pal;
        cx.title("Set up SkyFall", (x, y), w);
        y += 40.0;
        y += cx.text(
            "Three checks. Only the Gemini key is required.",
            TextStyle::para(14.0, REGULAR),
            (x, y),
            w,
            pal.sub,
        );
        y += 18.0;

        let gemini_h = 112.0;
        let card = (x, y, x + w, y + ROW_H * 2.0 + gemini_h);
        cx.card(card);
        let text_x = x + 56.0;

        // Microphone.
        let mic = data.check(CheckKind::Mic);
        self.tick(cx, (x + 28.0, y + ROW_H / 2.0), mic);
        let right = self.button(
            cx,
            check_label(mic),
            x + w - ROW_PAD,
            y + 16.0,
            false,
            Action::RunCheck(CheckKind::Mic),
            *mic != CheckState::Running,
        );
        Self::row_text(
            cx,
            "Microphone",
            Some(&detail(mic, "Not checked yet.")),
            text_x,
            y,
            right - 16.0 - text_x,
            ROW_H,
            true,
        );
        y += ROW_H;
        cx.separator(text_x, x + w, y);

        // Gemini key.
        let gem = data.check(CheckKind::Gemini);
        let gem_state = match (gem, &data.key_tail) {
            (CheckState::NotRun, Some(_)) => CheckState::Done {
                ok: true,
                detail: String::new(),
            },
            (s, _) => s.clone(),
        };
        self.tick(cx, (x + 28.0, y + 30.0), &gem_state);
        cx.text(
            "Gemini API key",
            TextStyle::line(14.0, REGULAR),
            (text_x, y + 14.0),
            w - 80.0,
            pal.text,
        );
        let explain = match (gem, &data.key_tail) {
            (CheckState::Done { ok: false, detail }, _) => detail.clone(),
            (CheckState::Running, _) => "Checking the key with Google.".into(),
            (_, Some(tail)) => {
                format!("Saved key ending in {tail}. Paste a new one to replace it.")
            }
            (_, None) => "Lets SkyFall see your screen and talk. A free key works.".into(),
        };
        let ew = cx
            .gfx
            .text_width(&explain, TextStyle::line(12.0, REGULAR))
            .min(w - 160.0);
        let explain_color = if matches!(gem, CheckState::Done { ok: false, .. }) {
            pal.text
        } else {
            pal.sub
        };
        cx.text(
            &explain,
            TextStyle::line(12.0, REGULAR),
            (text_x, y + 35.0),
            ew + 2.0,
            explain_color,
        );
        let link = (
            text_x + ew + 8.0,
            y + 33.0,
            text_x
                + ew
                + 8.0
                + cx.gfx
                    .text_width("Get a key", TextStyle::line(12.0, REGULAR)),
            y + 51.0,
        );
        cx.text(
            "Get a key",
            TextStyle::line(12.0, REGULAR),
            (link.0, y + 35.0),
            link.2 - link.0 + 2.0,
            pal.link,
        );
        cx.c.fill_rect((link.0, y + 51.0, link.2, y + 52.0), pal.link, 1.0);
        cx.hit(link, (link, 3.0), Action::GetKey, true, true);

        let typed = !self.key_text.is_empty();
        let (label, enabled) = if typed {
            ("Save and check", *gem != CheckState::Running)
        } else {
            (
                "Check",
                data.key_tail.is_some() && *gem != CheckState::Running,
            )
        };
        let fy = y + 64.0;
        let bl = self.button(
            cx,
            label,
            x + w - ROW_PAD,
            fy,
            true,
            Action::SaveKey,
            enabled,
        );
        let field = (text_x, fy, bl - 8.0, fy + 32.0);
        let focused = self.focus == Some(Action::KeyField);
        cx.c.fill_rrect(
            field,
            8.0,
            if pal.dark { pal.ground } else { pal.card },
            1.0,
        );
        cx.c.stroke_rrect(field, 8.0, 1.0, if focused { BLUE } else { pal.line }, 1.0);
        if focused {
            cx.c.fill_rect(
                (field.0 + 6.0, field.3 - 2.0, field.2 - 6.0, field.3),
                BLUE,
                1.0,
            );
        }
        let inner_w = field.2 - field.0 - 24.0;
        let shown = if typed {
            masked(&self.key_text)
        } else {
            String::new()
        };
        if typed {
            cx.text(
                &shown,
                TextStyle::line(13.0, REGULAR),
                (field.0 + 12.0, fy + 7.0),
                inner_w,
                pal.text,
            );
        } else {
            cx.text(
                "Paste key (starts with AIza)",
                TextStyle::line(13.0, REGULAR),
                (field.0 + 12.0, fy + 7.0),
                inner_w,
                pal.sub,
            );
        }
        if focused && (self.epoch.elapsed().as_millis() / 530) % 2 == 0 {
            let cw = if typed {
                cx.gfx
                    .text_width(&shown, TextStyle::line(13.0, REGULAR))
                    .min(inner_w)
            } else {
                0.0
            };
            cx.c.fill_rect(
                (
                    field.0 + 12.0 + cw,
                    fy + 8.0,
                    field.0 + 13.0 + cw,
                    fy + 24.0,
                ),
                pal.text,
                1.0,
            );
        }
        cx.hit(field, (field, 8.0), Action::KeyField, true, false);
        y += gemini_h;
        cx.separator(text_x, x + w, y);

        // Claude.
        let claude = data.check(CheckKind::Claude);
        self.tick(cx, (x + 28.0, y + ROW_H / 2.0), claude);
        let right = self.button(
            cx,
            check_label(claude),
            x + w - ROW_PAD,
            y + 16.0,
            false,
            Action::RunCheck(CheckKind::Claude),
            *claude != CheckState::Running,
        );
        Self::row_text(
            cx,
            "Claude, optional",
            Some(&detail(
                claude,
                "Hard tasks like 3D models use Claude when it is signed in.",
            )),
            text_x,
            y,
            right - 16.0 - text_x,
            ROW_H,
            true,
        );
        y += ROW_H + 20.0;

        let start_enabled = data.key_tail.is_some()
            && matches!(data.state, AgentState::Stopped | AgentState::Crashed);
        let label = if matches!(data.state, AgentState::Stopped | AgentState::Crashed) {
            "Start SkyFall"
        } else {
            "SkyFall is running"
        };
        let bl = self.button(
            cx,
            label,
            x + w,
            y,
            true,
            Action::StartFromSetup,
            start_enabled,
        );
        cx.text(
            "The key is stored only in SkyFall's own .env file and is never shown again.",
            TextStyle::line(12.0, REGULAR),
            (x, y + 8.0),
            bl - x - 12.0,
            pal.sub,
        );
        y + 32.0
    }

    fn tick(&self, cx: &Ctx<'_, '_>, c: (f32, f32), state: &CheckState) {
        let pal = cx.pal;
        match state {
            CheckState::NotRun => cx.c.stroke_circle(c, 10.0, 1.5, pal.sub, 1.0),
            CheckState::Running => {
                let a0 = self.epoch.elapsed().as_secs_f32() * 5.0;
                let pts: Vec<(f32, f32)> = (0..=24)
                    .map(|i| {
                        let a = a0 + i as f32 / 24.0 * std::f32::consts::PI * 1.5;
                        (c.0 + 9.25 * a.cos(), c.1 + 9.25 * a.sin())
                    })
                    .collect();
                cx.c.polyline(&pts, 1.8, CYAN, 1.0);
            }
            CheckState::Done { ok: true, .. } => {
                cx.c.fill_circle(c, 10.0, BLUE, 1.0);
                cx.c.polyline(
                    &[
                        (c.0 - 4.2, c.1 + 0.2),
                        (c.0 - 1.2, c.1 + 3.2),
                        (c.0 + 4.4, c.1 - 3.0),
                    ],
                    2.0,
                    0x00FF_FFFF,
                    1.0,
                );
            }
            CheckState::Done { ok: false, .. } => {
                cx.c.fill_circle(c, 10.0, AMBER, 1.0);
                cx.c.polyline(&[(c.0, c.1 - 4.5), (c.0, c.1 + 1.0)], 2.0, 0x0018_181B, 1.0);
                cx.c.fill_circle((c.0, c.1 + 4.3), 1.2, 0x0018_181B, 1.0);
            }
        }
    }

    fn settings_page(&self, cx: &mut Ctx<'_, '_>, x: f32, mut y: f32, w: f32, data: &Data) -> f32 {
        let pal = cx.pal;
        let s = &data.settings;
        cx.title("Settings", (x, y), w);
        y += 52.0;
        let card = (x, w);

        y = cx.section("Voice", x, y, w);
        cx.card((x, y, x + w, y + 2.0 * ROW_H));
        y = self.switch_row(
            cx,
            card,
            y,
            "Use the microphone",
            "Off means typed commands only",
            !s.typed_only,
            Action::ToggleMic,
        );
        cx.separator(x + ROW_PAD, x + w, y);
        y = self.switch_row(
            cx,
            card,
            y,
            "Speak replies aloud",
            "Replies always appear as notes beside what they are about",
            s.voice_replies,
            Action::ToggleVoice,
        );
        y += 22.0;

        y = cx.section("Safety", x, y, w);
        cx.card((x, y, x + w, y + 3.0 * ROW_H));
        // Confirmation mode: segmented control.
        let seg_w = 176.0;
        let seg = (
            x + w - ROW_PAD - seg_w,
            y + (ROW_H - 32.0) / 2.0,
            x + w - ROW_PAD,
            y + (ROW_H + 32.0) / 2.0,
        );
        let explain = match s.confirm_mode {
            ConfirmMode::Countdown => "Countdown lets it go ahead unless you stop it",
            ConfirmMode::Explicit => "Ask me waits for \u{201C}yes\u{201D} or Ctrl+Space",
        };
        Self::row_text(
            cx,
            "Before sending or deleting",
            Some(explain),
            x + ROW_PAD,
            y,
            seg.0 - x - 2.0 * ROW_PAD,
            ROW_H,
            true,
        );
        cx.c.fill_rrect(seg, 8.0, pal.track, 1.0);
        let half = seg_w / 2.0;
        let target = if s.confirm_mode == ConfirmMode::Countdown {
            0.0
        } else {
            1.0
        };
        let t = self.seg_anim.map_or(1.0, |at| {
            ease_out(at.elapsed().as_secs_f32() / ANIM.as_secs_f32())
        });
        let pos = (1.0 - target) * (1.0 - t) + target * t;
        let pos = if self.seg_anim.is_some() { pos } else { target };
        let thumb = (
            seg.0 + 2.0 + pos * (half - 2.0),
            seg.1 + 2.0,
            seg.0 + half + pos * (half - 2.0),
            seg.3 - 2.0,
        );
        if !pal.dark {
            cx.c.fill_rrect(
                (thumb.0, thumb.1 + 1.0, thumb.2, thumb.3 + 1.0),
                6.0,
                0,
                0.10,
            );
        }
        cx.c.fill_rrect(thumb, 6.0, pal.thumb, 1.0);
        for (i, (mode, label)) in [
            (ConfirmMode::Countdown, "Countdown"),
            (ConfirmMode::Explicit, "Ask me"),
        ]
        .into_iter()
        .enumerate()
        {
            let r = (
                seg.0 + half * i as f32,
                seg.1,
                seg.0 + half * (i as f32 + 1.0),
                seg.3,
            );
            let on = s.confirm_mode == mode;
            let style = TextStyle::centered(13.0, if on { SEMIBOLD } else { REGULAR });
            text_in(
                cx,
                label,
                style,
                r,
                if on { pal.text } else { pal.sub },
                1.0,
            );
            cx.hit(
                r,
                (inflate(r, -2.0), 6.0),
                Action::Confirm(mode),
                true,
                false,
            );
        }
        y += ROW_H;
        cx.separator(x + ROW_PAD, x + w, y);

        // Countdown length: stepper.
        let enabled = s.confirm_mode == ConfirmMode::Countdown;
        let st = (x + w - ROW_PAD - 108.0, y + 16.0, x + w - ROW_PAD, y + 48.0);
        Self::row_text(
            cx,
            "Countdown length",
            (!enabled).then_some("Only used with Countdown"),
            x + ROW_PAD,
            y,
            st.0 - x - 2.0 * ROW_PAD,
            ROW_H,
            enabled,
        );
        let a = if enabled { 1.0 } else { 0.4 };
        cx.c.fill_rrect(st, 8.0, pal.card, 1.0);
        cx.c.stroke_rrect(st, 8.0, 1.0, pal.line, a);
        let minus = (st.0, st.1, st.0 + 32.0, st.3);
        let plus = (st.2 - 32.0, st.1, st.2, st.3);
        for (r, act, can) in [
            (minus, Action::CountdownLess, s.countdown_s > 2),
            (plus, Action::CountdownMore, s.countdown_s < 10),
        ] {
            let on = enabled && can;
            if on && self.wash(act) > 0.0 {
                cx.c.fill_rrect(
                    inflate(r, -2.0),
                    6.0,
                    pal.wash,
                    pal.wash_alpha * self.wash(act),
                );
            }
            let (mx, my) = ((r.0 + r.2) / 2.0, (r.1 + r.3) / 2.0);
            let col = if on { pal.text } else { pal.faint };
            cx.c.polyline(&[(mx - 5.0, my), (mx + 5.0, my)], 1.6, col, 1.0);
            if act == Action::CountdownMore {
                cx.c.polyline(&[(mx, my - 5.0), (mx, my + 5.0)], 1.6, col, 1.0);
            }
            cx.hit(r, (r, 8.0), act, on, false);
        }
        cx.c.fill_rect((minus.2, st.1, minus.2 + 1.0, st.3), pal.line, a);
        cx.c.fill_rect((plus.0 - 1.0, st.1, plus.0, st.3), pal.line, a);
        text_in(
            cx,
            &format!("{} s", s.countdown_s),
            TextStyle::centered(13.0, SEMIBOLD),
            (minus.2, st.1, plus.0, st.3),
            if enabled { pal.text } else { pal.faint },
            1.0,
        );
        y += ROW_H;
        cx.separator(x + ROW_PAD, x + w, y);
        y = self.switch_row(
            cx,
            card,
            y,
            "Watch only",
            "SkyFall explains and points, but never clicks or types",
            s.watch_only,
            Action::ToggleWatch,
        );
        y += 22.0;

        y = cx.section("Startup", x, y, w);
        cx.card((x, y, x + w, y + 2.0 * ROW_H));
        y = self.switch_row(
            cx,
            card,
            y,
            "Start with Windows",
            "SkyFall opens in the background when you sign in",
            data.startup,
            Action::ToggleStartup,
        );
        cx.separator(x + ROW_PAD, x + w, y);
        y = self.switch_row(
            cx,
            card,
            y,
            "Listen as soon as it starts",
            "Otherwise press Ctrl+Space when you need it",
            data.prefs.listen_on_start,
            Action::ToggleListenOnStart,
        );
        y += 22.0;

        y = cx.section("Screen recording", x, y, w);
        cx.card((x, y, x + w, y + ROW_H));
        y = self.switch_row(
            cx,
            card,
            y,
            "Show notes in recordings",
            "OBS and screen sharing see notes and the status dot",
            s.visible_to_recorders,
            Action::ToggleRecorders,
        );
        y += 18.0;

        if let Some(notice) = &data.notice {
            cx.c.fill_circle((x + 4.0, y + 9.0), 3.0, AMBER, 1.0);
            y += cx.text(
                notice,
                TextStyle::para(12.0, REGULAR),
                (x + 14.0, y),
                w - 14.0,
                pal.text,
            ) + 8.0;
        }
        if data.restart_needed {
            cx.c.fill_circle((x + 4.0, y + 9.0), 3.0, CYAN, 1.0);
            let msg = "Changes apply the next time SkyFall starts.";
            let mw = cx.gfx.text_width(msg, TextStyle::line(12.0, REGULAR));
            cx.text(
                msg,
                TextStyle::line(12.0, REGULAR),
                (x + 14.0, y),
                mw + 4.0,
                pal.sub,
            );
            let lx = x + 14.0 + mw + 8.0;
            let lw = cx
                .gfx
                .text_width("Restart now", TextStyle::line(12.0, REGULAR));
            cx.text(
                "Restart now",
                TextStyle::line(12.0, REGULAR),
                (lx, y),
                lw + 4.0,
                pal.link,
            );
            cx.c.fill_rect((lx, y + 16.0, lx + lw, y + 17.0), pal.link, 1.0);
            let r = (lx, y - 2.0, lx + lw, y + 18.0);
            cx.hit(r, (r, 3.0), Action::Restart, true, true);
            y += 20.0;
        }
        y
    }

    /// "Version X is available. Update now", or how the update is going.
    fn update_line(
        cx: &mut Ctx<'_, '_>,
        x: f32,
        y: f32,
        w: f32,
        update: &crate::update::UpdateState,
    ) -> f32 {
        use crate::update::UpdateState;
        let pal = cx.pal;
        let (msg, link, dot) = match update {
            UpdateState::None => return y,
            UpdateState::Available { version } => (
                format!("SkyFall {version} is available. Your key and settings are kept."),
                true,
                CYAN,
            ),
            UpdateState::Downloading { version } => (
                format!("Downloading SkyFall {version}. It restarts by itself when ready."),
                false,
                CYAN,
            ),
            UpdateState::Restarting => ("Restarting into the new version.".to_owned(), false, CYAN),
            UpdateState::Failed(e) => (e.clone(), false, AMBER),
        };
        let style = TextStyle::line(12.0, REGULAR);
        cx.c.fill_circle((x + 4.0, y + 9.0), 3.0, dot, 1.0);
        let mw = cx.gfx.text_width(&msg, style).min(w - 120.0);
        cx.text(&msg, style, (x + 14.0, y), mw + 4.0, pal.sub);
        if link {
            let lx = x + 14.0 + mw + 8.0;
            let lw = cx.gfx.text_width("Update now", style);
            cx.text("Update now", style, (lx, y), lw + 4.0, pal.link);
            cx.c.fill_rect((lx, y + 16.0, lx + lw, y + 17.0), pal.link, 1.0);
            let r = (lx, y - 2.0, lx + lw, y + 18.0);
            cx.hit(r, (r, 3.0), Action::Update, true, true);
        }
        y + 28.0
    }

    fn about(cx: &mut Ctx<'_, '_>, x: f32, mut y: f32, w: f32) -> f32 {
        let pal = cx.pal;
        cx.title("About", (x, y), w);
        y += 52.0;
        cx.card((x, y, x + w, y + 3.0 * ROW_H));
        let version = format!(
            "Version {}",
            crate::update::installed_version()
                .unwrap_or_else(|| env!("CARGO_PKG_VERSION").to_owned())
        );
        Self::row_text(
            cx,
            "SkyFall",
            Some(&version),
            x + ROW_PAD,
            y,
            w - 32.0,
            ROW_H,
            true,
        );
        y += ROW_H;
        cx.separator(x + ROW_PAD, x + w, y);
        let style = TextStyle::centered(13.0, SEMIBOLD);
        let bw = cx.gfx.text_width("Open folder", style) + 30.0;
        Self::row_text(
            cx,
            "Files",
            Some("Everything SkyFall keeps stays in its own folder"),
            x + ROW_PAD,
            y,
            w - bw - 48.0,
            ROW_H,
            true,
        );
        let r = (x + w - ROW_PAD - bw, y + 16.0, x + w - ROW_PAD, y + 48.0);
        cx.c.fill_rrect(r, 8.0, pal.card, 1.0);
        cx.c.stroke_rrect(r, 8.0, 1.0, pal.line, 1.0);
        text_in(cx, "Open folder", style, r, pal.text, 1.0);
        cx.hit(r, (r, 8.0), Action::OpenFolder, true, false);
        y += ROW_H;
        cx.separator(x + ROW_PAD, x + w, y);
        Self::row_text(
            cx,
            "Emergency stop",
            Some("Press Esc twice to stop at once and turn SkyFall off"),
            x + ROW_PAD,
            y,
            w - 32.0,
            ROW_H,
            true,
        );
        y + ROW_H
    }
}

fn check_label(state: &CheckState) -> &'static str {
    match state {
        CheckState::NotRun => "Check",
        CheckState::Running => "Checking",
        CheckState::Done { .. } => "Check again",
    }
}

fn detail(state: &CheckState, idle: &str) -> String {
    match state {
        CheckState::NotRun => idle.to_owned(),
        CheckState::Running => "Checking\u{2026}".to_owned(),
        CheckState::Done { detail, .. } => detail.clone(),
    }
}

fn text_in(cx: &Ctx<'_, '_>, s: &str, style: TextStyle, r: Rect, rgb: u32, a: f32) {
    if let Some(layout) = cx.gfx.layout(s, style, r.2 - r.0) {
        let h = Gfx::measure(&layout).1;
        cx.c.text(&layout, (r.0, r.1 + ((r.3 - r.1) - h) / 2.0), rgb, a);
    }
}

/// White glyph for a nav tile, drawn in a 16-unit box at `o` (tile 22, glyph 16).
fn nav_glyph(c: &Canvas<'_>, page: Page, o: (f32, f32), tile: u32) {
    let p = |x: f32, y: f32| (o.0 + x, o.1 + y);
    let white = 0x00FF_FFFF;
    let w = 1.6;
    match page {
        Page::Home => c.polyline(
            &[
                p(2.5, 7.4),
                p(8.0, 3.0),
                p(13.5, 7.4),
                p(13.5, 13.2),
                p(9.6, 13.2),
                p(9.6, 10.0),
                p(6.4, 10.0),
                p(6.4, 13.2),
                p(2.5, 13.2),
                p(2.5, 7.4),
            ],
            w,
            white,
            1.0,
        ),
        Page::Setup => {
            for y in [4.5, 8.0, 11.5] {
                c.fill_circle(p(3.4, y), 1.1, white, 1.0);
                c.polyline(&[p(6.2, y), p(13.2, y)], w, white, 1.0);
            }
        }
        Page::Settings => {
            c.polyline(&[p(2.5, 5.0), p(13.5, 5.0)], w, white, 1.0);
            c.polyline(&[p(2.5, 11.0), p(13.5, 11.0)], w, white, 1.0);
            for (x, y) in [(6.0, 5.0), (10.5, 11.0)] {
                c.fill_circle(p(x, y), 2.2, tile, 1.0);
                c.stroke_circle(p(x, y), 2.0, w, white, 1.0);
            }
        }
        Page::About => {
            c.stroke_circle(p(8.0, 8.0), 5.6, w, white, 1.0);
            c.polyline(&[p(8.0, 7.4), p(8.0, 10.8)], w, white, 1.0);
            c.fill_circle(p(8.0, 5.1), 1.0, white, 1.0);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{masked, mix, uptime_text, Action, Hit, Page, View};
    use std::time::Duration;

    #[test]
    fn uptime_reads_naturally() {
        assert_eq!(
            uptime_text(Duration::from_secs(20)),
            "Running for less than a minute."
        );
        assert_eq!(uptime_text(Duration::from_secs(60)), "Running for 1 min.");
        assert_eq!(
            uptime_text(Duration::from_secs(12 * 60)),
            "Running for 12 min."
        );
        assert_eq!(
            uptime_text(Duration::from_secs(150 * 60)),
            "Running for 2 h 30 min."
        );
    }

    #[test]
    fn key_is_never_shown_in_clear() {
        let m = masked("AIzaSyFakeKey");
        assert!(!m.contains("AIza"));
        assert_eq!(m.chars().count(), 13);
        assert_eq!(masked(&"x".repeat(200)).chars().count(), 48);
    }

    #[test]
    fn colours_mix_between_ends() {
        assert_eq!(mix(0x0000_0000, 0x00FF_FFFF, 0.0), 0);
        assert_eq!(mix(0x0000_0000, 0x00FF_FFFF, 1.0), 0x00FF_FFFF);
        assert_eq!(mix(0x0000_0000, 0x0000_00FF, 0.5), 0x0000_0080);
    }

    #[test]
    fn topmost_hit_wins() {
        let a = Hit {
            rect: (0.0, 0.0, 100.0, 100.0),
            ring: ((0.0, 0.0, 1.0, 1.0), 0.0),
            action: Action::Nav(Page::Home),
            enabled: true,
            link: false,
        };
        let b = Hit {
            rect: (10.0, 10.0, 20.0, 20.0),
            action: Action::Start,
            ..a
        };
        assert_eq!(
            View::hit_at(&[a, b], (15.0, 15.0)).map(|h| h.action),
            Some(Action::Start)
        );
        assert_eq!(
            View::hit_at(&[a, b], (50.0, 50.0)).map(|h| h.action),
            Some(Action::Nav(Page::Home))
        );
        assert_eq!(View::hit_at(&[a, b], (150.0, 50.0)), None);
    }
}
