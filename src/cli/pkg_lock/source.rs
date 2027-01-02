//! Check decoded package sources before selecting a cache or vendor tree.
fn url_text(value: &str) -> bool {
    !value.bytes().any(|b| b <= b' ' || b == 0x7f)
}

fn authority(rest: &str) -> bool {
    let auth = rest.split('/').next().unwrap_or_default();
    let valid = |s: &str| !s.is_empty() && !s.starts_with('-');
    match auth.rsplit_once('@') {
        Some((user, host)) => valid(user) && valid(host),
        None => valid(auth),
    }
}

pub(super) fn https(url: &str) -> bool {
    url.strip_prefix("https://").is_some_and(authority) && url_text(url)
}

pub(super) fn git(url: &str, rev: &str) -> bool {
    if rev.is_empty() || rev.starts_with('-') || rev.contains("..") || rev.contains([':', '#'])
        || !url_text(rev) || !url_text(url)
    {
        return false;
    }
    if let Some(rest) = url.strip_prefix("git@") {
        return rest.split_once(':').is_some_and(|(host, path)| {
            !host.is_empty() && !host.starts_with('-') && !host.contains('/') && !path.is_empty()
        });
    }
    if let Some(path) = url.strip_prefix("file://") { return !path.is_empty(); }
    url.strip_prefix("https://").or_else(|| url.strip_prefix("ssh://")).is_some_and(authority)
}

pub(super) fn check(source: &str, name: &str) -> Result<(), String> {
    let valid = if let Some(path) = source.strip_prefix("path:") {
        !path.is_empty()
    } else if let Some(url) = source.strip_prefix("url:") {
        https(url)
    } else if let Some(pin) = source.strip_prefix("git:") {
        pin.rsplit_once('#').is_some_and(|(url, rev)| git(url, rev))
    } else if let Some((base, _)) = source.strip_prefix("registry:").and_then(|s| s.rsplit_once('#')) {
        // A file registry is stored in filesystem spelling, including spaces.
        if let Some(path) = base.strip_prefix("file://") {
            !path.is_empty()
        } else if base.as_bytes().get(..7).is_some_and(|s| s.eq_ignore_ascii_case(b"file://")) {
            return Err("lock_file_registry_denied".into());
        } else {
            https(base)
        }
    } else {
        false
    };
    if !valid { return Err(format!("lock_bad_source:{name}")); }
    Ok(())
}
