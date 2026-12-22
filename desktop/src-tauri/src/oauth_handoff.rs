//! Brings an integration's OAuth sign-in back from the system browser.
//!
//! The web app marks a sign-in that the desktop app started with a `.desktop`
//! state suffix. The callback page in the browser then opens
//! `onyx://oauth-callback?origin=..&path=..`, and the app completes the
//! callback on its own server, where the main window has the session.

use std::collections::VecDeque;
use std::sync::Mutex;
use std::time::Duration;

use tauri::{AppHandle, Manager};
use url::Url;

use crate::main_window;
use crate::state::AppState;

const HOST: &str = "oauth-callback";
const STATE_SUFFIX: &str = ".desktop";
/// How long the waiting page has to take the callback.
const CLAIM_TIMEOUT: Duration = Duration::from_secs(2);
const REMEMBERED_CALLBACKS: usize = 32;

/// The callback pages of the web app; the same list as
/// `web/src/lib/oauth/desktopCallback.ts`.
fn is_callback_path(path: &str) -> bool {
    let is_slug = |segment: &str| {
        !segment.is_empty()
            && segment
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
    };
    let segments: Vec<&str> = path.split('/').collect();
    match segments.as_slice() {
        ["", "mcp" | "federated", "oauth", "callback"] | ["", "oauth-config", "callback"] => true,
        ["", "admin", "connectors", source, "oauth", "callback"]
        | ["", "connector", "oauth", "callback", source] => is_slug(source),
        _ => false,
    }
}

/// The callback on the server that `link` names, without the state suffix.
/// `None` if the link is not a callback that a desktop app on `server` started.
fn callback_url(server: &Url, link: &Url) -> Option<Url> {
    let param = |name: &str| {
        link.query_pairs()
            .find(|(key, _)| key == name)
            .map(|(_, value)| value.into_owned())
    };
    // The code belongs to the server that started the sign-in.
    if param("origin")? != server.origin().ascii_serialization() {
        return None;
    }
    let mut url = main_window::server_url_join(server, &param("path")?).ok()?;
    if !is_callback_path(url.path()) {
        return None;
    }
    let mut marked = false;
    let pairs: Vec<(String, String)> = url
        .query_pairs()
        .map(|(key, value)| match value.strip_suffix(STATE_SUFFIX) {
            Some(state) if key == "state" => {
                marked = true;
                (key.into_owned(), state.to_string())
            }
            _ => (key.into_owned(), value.into_owned()),
        })
        .collect();
    if !marked {
        return None;
    }
    url.query_pairs_mut().clear().extend_pairs(pairs);
    url.set_fragment(None);
    Some(url)
}

/// False if `url` was delivered before. The browser page can open the same
/// link again (its button), but the code works only once.
fn first_delivery(url: &Url) -> bool {
    static SEEN: Mutex<VecDeque<String>> = Mutex::new(VecDeque::new());
    let mut seen = SEEN.lock().unwrap_or_else(|p| p.into_inner());
    if seen.iter().any(|known| known == url.as_str()) {
        return false;
    }
    if seen.len() == REMEMBERED_CALLBACKS {
        seen.pop_front();
    }
    seen.push_back(url.to_string());
    true
}

fn claim_script(url: &Url) -> String {
    let url = serde_json::Value::from(url.as_str());
    format!("window.__ONYX_DESKTOP__?.claimOAuthCallback?.({url}) === true")
}

/// Handles `onyx://oauth-callback?origin=..&path=..` from the browser.
pub fn handle_callback(app: &AppHandle, link: &Url) {
    if link.scheme() != "onyx" || link.host_str() != Some(HOST) {
        return;
    }
    let Ok((server, token)) = app.state::<AppState>().session() else {
        log::warn!("ignored an integration sign-in callback: no app session");
        return;
    };
    let Some(url) = Url::parse(&server)
        .ok()
        .and_then(|server| callback_url(&server, link))
    else {
        log::warn!("ignored an onyx:// integration sign-in callback that is not for this server");
        return;
    };
    let repeated = !first_delivery(&url);
    let app = app.clone();
    // Not in the deep-link listener: a window that is built there deadlocks.
    tauri::async_runtime::spawn(async move {
        if repeated {
            if let Some(window) = app.get_webview_window(main_window::LABEL) {
                crate::windows::bring_forward(&app, &window);
            }
        } else if !claimed_by_page(&app, &url).await {
            if let Err(e) = main_window::open_url(&app, &server, &token, url).await {
                log::warn!("could not open the integration sign-in callback: {e}");
            }
        }
    });
}

/// Lets the page that started the sign-in complete it in place, so the page
/// keeps its state. False when that page is gone or does not answer; the main
/// window then loads the callback itself.
async fn claimed_by_page(app: &AppHandle, url: &Url) -> bool {
    let Some(window) = app.get_webview_window(main_window::LABEL) else {
        return false;
    };
    // The URL holds the code: only a page of the server gets it.
    if !window.url().is_ok_and(|page| page.origin() == url.origin()) {
        return false;
    }
    let (answer, mut answers) = tokio::sync::mpsc::unbounded_channel();
    let asked = window.eval_with_callback(claim_script(url), move |result| {
        let _ = answer.send(result.trim() == "true");
    });
    if asked.is_err() {
        return false;
    }
    let claimed = matches!(
        tokio::time::timeout(CLAIM_TIMEOUT, answers.recv()).await,
        Ok(Some(true))
    );
    if claimed {
        crate::windows::bring_forward(app, &window);
    }
    claimed
}

#[cfg(test)]
mod tests {
    use super::*;

    const SERVER: &str = "https://onyx.example.com";

    fn mapped(origin: &str, path: &str) -> Option<String> {
        let mut link = Url::parse("onyx://oauth-callback").unwrap();
        link.query_pairs_mut()
            .append_pair("origin", origin)
            .append_pair("path", path);
        callback_url(&Url::parse(SERVER).unwrap(), &link).map(|url| url.to_string())
    }

    #[test]
    fn a_callback_loses_the_desktop_state_suffix() {
        assert_eq!(
            mapped(
                SERVER,
                "/mcp/oauth/callback?code=a.desktop&state=s1.desktop"
            )
            .as_deref(),
            Some("https://onyx.example.com/mcp/oauth/callback?code=a.desktop&state=s1")
        );
        for path in [
            "/federated/oauth/callback?code=c&state=s.desktop",
            "/oauth-config/callback?code=c&state=s.desktop",
            "/admin/connectors/google-drive/oauth/callback?code=c&state=s.desktop",
            "/connector/oauth/callback/egnyte?code=c&state=s.desktop",
            "/mcp/oauth/callback?error=access_denied&state=s.desktop",
        ] {
            assert!(mapped(SERVER, path).is_some(), "{path}");
        }
    }

    #[test]
    fn other_links_are_ignored() {
        for path in [
            "//evil.example/mcp/oauth/callback?state=s.desktop",
            "https://evil.example/mcp/oauth/callback?state=s.desktop",
            "/\\evil.example/mcp/oauth/callback?state=s.desktop",
            "mcp/oauth/callback?state=s.desktop",
            "/app?state=s.desktop",
            "/mcp/oauth/callback/../../app?state=s.desktop",
            "/admin/connectors/../oauth/callback?state=s.desktop",
            "/admin/connectors/a.b/oauth/callback?state=s.desktop",
            "/mcp/oauth/callback?code=c&state=plain",
            "/mcp/oauth/callback?code=c",
        ] {
            assert_eq!(mapped(SERVER, path), None, "{path}");
        }
        assert_eq!(
            mapped(
                "https://other.example.com",
                "/mcp/oauth/callback?state=s.desktop"
            ),
            None
        );
    }

    #[test]
    fn a_repeated_callback_is_delivered_once() {
        let url =
            Url::parse("https://onyx.example.com/mcp/oauth/callback?code=once&state=s").unwrap();
        assert!(first_delivery(&url));
        assert!(!first_delivery(&url));
    }

    #[test]
    fn the_claim_script_quotes_the_url() {
        let url = Url::parse("https://onyx.example.com/mcp/oauth/callback?code=a\"b").unwrap();
        assert_eq!(
            claim_script(&url),
            "window.__ONYX_DESKTOP__?.claimOAuthCallback?.(\"https://onyx.example.com/mcp/oauth/callback?code=a%22b\") === true"
        );
    }
}
