//! The agent's console lines, turned into rows for the activity list.
//!
//! The brain prints `HH:MM:SS.mmm [Tag] message`. Rows keep the time, a short kind and the
//! text; failures and blocks are flagged so the window can keep them marked until seen.

use std::collections::VecDeque;

/// Rows kept in memory; older ones scroll away.
pub const MAX_ROWS: usize = 400;

/// How a row should read.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RowKind {
    /// Something the user said.
    You,
    /// An action SkyFall took or is taking.
    Action,
    /// SkyFall's answer to the user.
    Reply,
    /// A failure or a block that needs the user's eyes.
    Problem,
    /// Status and diagnostics.
    Info,
}

/// One activity row.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Row {
    /// `HH:MM:SS` local time.
    pub time: String,
    /// Short label shown in the kind column.
    pub label: String,
    /// The message.
    pub text: String,
    /// How the row reads.
    pub kind: RowKind,
}

/// Tags that are only timing noise for a person reading the list.
const NOISE_TAGS: [&str; 5] = ["Usage", "Speech", "Locate", "Policy", "Input"];

/// Parse one console line. Returns `None` for noise and for lines that are not activity.
#[must_use]
pub fn parse_line(line: &str) -> Option<Row> {
    let line = line.trim_end();
    let (clock, rest) = line.split_once(' ')?;
    if clock.len() < 8
        || !clock.as_bytes()[..8].iter().enumerate().all(|(i, b)| {
            if i == 2 || i == 5 {
                *b == b':'
            } else {
                b.is_ascii_digit()
            }
        })
    {
        return None;
    }
    let rest = rest.strip_prefix('[')?;
    let (tag, text) = rest.split_once("] ")?;
    if NOISE_TAGS.contains(&tag) {
        return None;
    }
    let text = text.trim();
    if text.is_empty() {
        return None;
    }
    let lower = text.to_ascii_lowercase();
    let problem = lower.contains(" failed")
        || lower.contains(" blocked")
        || lower.contains("could not")
        || lower.contains("unavailable")
        || tag == "Reason";
    let (label, kind) = match tag {
        "You" => ("You".to_owned(), RowKind::You),
        "SkyFall" => ("SkyFall".to_owned(), RowKind::Reply),
        "Action" => {
            let verb = text.split_whitespace().next().unwrap_or("Action");
            (
                title_case(verb),
                if problem {
                    RowKind::Problem
                } else {
                    RowKind::Action
                },
            )
        }
        "Tool" => return None,
        _ => (
            tag.to_owned(),
            if problem {
                RowKind::Problem
            } else {
                RowKind::Info
            },
        ),
    };
    Some(Row {
        time: clock[..8].to_owned(),
        label,
        text: tidy_action(tag, text),
        kind,
    })
}

/// `click dispatched 403 ms` reads better as `dispatched · 403 ms`; the verb is the label.
fn tidy_action(tag: &str, text: &str) -> String {
    if tag != "Action" {
        return text.to_owned();
    }
    let mut parts = text.splitn(2, ' ');
    let _verb = parts.next();
    parts.next().unwrap_or(text).trim().to_owned()
}

fn title_case(word: &str) -> String {
    let word = word.replace('_', " ");
    let mut chars = word.chars();
    match chars.next() {
        Some(first) => first.to_uppercase().chain(chars).collect(),
        None => String::new(),
    }
}

/// Bounded activity history shared between the reader thread and the window.
#[derive(Debug, Default)]
pub struct Activity {
    rows: VecDeque<Row>,
    /// Problems the user has not looked at yet.
    unseen_problems: usize,
}

impl Activity {
    /// Add a row, dropping the oldest past [`MAX_ROWS`].
    pub fn push(&mut self, row: Row) {
        if row.kind == RowKind::Problem {
            self.unseen_problems += 1;
        }
        if self.rows.len() == MAX_ROWS {
            self.rows.pop_front();
        }
        self.rows.push_back(row);
    }

    /// Newest first.
    pub fn newest(&self) -> impl Iterator<Item = &Row> {
        self.rows.iter().rev()
    }

    /// Number of rows held.
    #[cfg(test)]
    #[must_use]
    pub fn len(&self) -> usize {
        self.rows.len()
    }

    /// Problems not yet seen on the Status page.
    #[must_use]
    pub const fn unseen_problems(&self) -> usize {
        self.unseen_problems
    }

    /// The user looked at the list.
    pub fn mark_seen(&mut self) {
        self.unseen_problems = 0;
    }

    /// Forget everything (a new run).
    pub fn clear(&mut self) {
        self.rows.clear();
        self.unseen_problems = 0;
    }
}

#[cfg(test)]
mod tests {
    use super::{parse_line, Activity, RowKind, MAX_ROWS};

    #[test]
    fn parses_actions_replies_and_problems() {
        let a = parse_line("22:43:56.356 [Action] click dispatched 403 ms").unwrap();
        assert_eq!(
            (a.time.as_str(), a.label.as_str(), a.kind),
            ("22:43:56", "Click", RowKind::Action)
        );
        assert_eq!(a.text, "dispatched 403 ms");
        let r = parse_line("22:44:15.241 [Reason] Multiple matching windows.").unwrap();
        assert_eq!(r.kind, RowKind::Problem);
        let f = parse_line("22:44:39.392 [Action] click failed 6768 ms").unwrap();
        assert_eq!(f.kind, RowKind::Problem);
        let y = parse_line("22:40:12.824 [You] Open Blender for me.").unwrap();
        assert_eq!(y.kind, RowKind::You);
        assert_eq!(
            parse_line("22:44:15.241 [SkyFall] Opening WhatsApp")
                .unwrap()
                .kind,
            RowKind::Reply
        );
    }

    #[test]
    fn drops_noise_and_foreign_lines() {
        assert!(parse_line("22:40:04.134 [Usage] input=16581 output=106").is_none());
        assert!(parse_line("22:40:04.134 [Tool] click +3 ms since transcript").is_none());
        assert!(parse_line("2026-12-17T17:09:37Z  INFO skyfall_daemon: listening").is_none());
        assert!(parse_line("SkyFall ready | model=gemini").is_none());
        assert!(parse_line("").is_none());
    }

    #[test]
    fn history_is_bounded_and_tracks_unseen_problems() {
        let mut act = Activity::default();
        for _ in 0..(MAX_ROWS + 5) {
            act.push(parse_line("10:00:00.000 [Action] click failed 1 ms").unwrap());
        }
        assert_eq!(act.len(), MAX_ROWS);
        assert_eq!(act.unseen_problems(), MAX_ROWS + 5);
        act.mark_seen();
        assert_eq!(act.unseen_problems(), 0);
    }
}
