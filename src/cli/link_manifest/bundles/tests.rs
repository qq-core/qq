use super::*;
use std::sync::atomic::{AtomicU64, Ordering};

#[test]
fn temp_inside_any_package_root_uses_an_external_bundle_stage() {
    static NEXT_TEST: AtomicU64 = AtomicU64::new(0);
    let id = NEXT_TEST.fetch_add(1, Ordering::Relaxed);
    let graph = std::env::temp_dir().join(format!("qq-stage-root-{}-{id}", std::process::id()));
    let package = graph.join("package");
    let dependency = graph.join("dependency");
    let temp = dependency.join("tmp");
    fs::create_dir_all(&package).unwrap();
    fs::create_dir_all(&temp).unwrap();
    let package = fs::canonicalize(package).unwrap();
    let dependency = fs::canonicalize(dependency).unwrap();
    let temp = fs::canonicalize(temp).unwrap();
    let stage = create_stage_root_at(&temp, &[package.clone(), dependency.clone()]).unwrap();
    assert!(!stage.starts_with(&package), "{}", stage.display());
    assert!(!stage.starts_with(&dependency), "{}", stage.display());
    #[cfg(unix)]
    {
        let standard_temps = [
            fs::canonicalize("/tmp").ok(),
            fs::canonicalize("/var/tmp").ok(),
        ];
        assert!(
            standard_temps
                .iter()
                .flatten()
                .any(|base| stage.parent() == Some(base.as_path()))
        );
    }
    fs::remove_dir_all(stage).unwrap();
    fs::remove_dir_all(graph).unwrap();
}

#[test]
fn stage_matches_pin_and_uses_a_private_tree() {
    static NEXT_TEST: AtomicU64 = AtomicU64::new(0);
    let id = NEXT_TEST.fetch_add(1, Ordering::Relaxed);
    let root = std::env::temp_dir().join(format!("qq-bundle-pin-{}-{id}", std::process::id()));
    fs::create_dir_all(root.join("src")).unwrap();
    fs::write(
        root.join("src/bridge.c"),
        "int bridge(void) { return 7; }\n",
    )
    .unwrap();
    fs::write(root.join(".env-canary"), "private\n").unwrap();
    let root = fs::canonicalize(root).unwrap();
    let pin = crate::cli::pkg_tree::hash_package(&root).unwrap();
    let mut spec = Spec {
        c_sources: vec!["src/bridge.c".into()],
        ..Spec::default()
    };
    let mut stage = BundleStage::default();
    stage_bundles(
        &root,
        std::slice::from_ref(&root),
        &mut spec,
        &mut stage,
        Some(&pin),
    )
    .unwrap();
    assert!(Path::new(&spec.c_sources[0]).ends_with(Path::new("src").join("bridge.c")));
    assert!(!stage.roots[0].join("package/.env-canary").exists());
    assert_eq!(
        crate::cli::pkg_tree::hash_bundle_package(&root).unwrap(),
        crate::cli::pkg_tree::hash_bundle_package(&stage.roots[0].join("package")).unwrap()
    );
    assert_ne!(
        pin,
        crate::cli::pkg_tree::hash_package(&stage.roots[0].join("package")).unwrap()
    );
    let objects = stage
        .compile_sources(
            Path::new(spec.bundle_root.as_deref().unwrap()),
            &spec.c_sources,
            &spec.include_dirs,
            "2",
            false,
        )
        .unwrap();
    assert_eq!(objects.len(), 1);
    assert!(Path::new(&objects[0]).starts_with(stage.roots[0].join("objects")));
    assert!(!Path::new(&objects[0]).starts_with(spec.bundle_root.as_deref().unwrap()));
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        assert_eq!(
            fs::metadata(&stage.roots[0]).unwrap().permissions().mode() & 0o777,
            0o700
        );
    }

    fs::write(
        root.join("src/bridge.c"),
        "int bridge(void) { return 8; }\n",
    )
    .unwrap();
    let mut changed = Spec {
        c_sources: vec!["src/bridge.c".into()],
        ..Spec::default()
    };
    let error = stage_bundles(
        &root,
        std::slice::from_ref(&root),
        &mut changed,
        &mut BundleStage::default(),
        Some(&pin),
    )
    .unwrap_err();
    assert_eq!(error, "sha_mismatch");
    fs::remove_dir_all(root).unwrap();
}

#[test]
fn environment_paths_are_case_insensitive_and_hashed() {
    assert!(!valid_bundle_path(".ENV/bridge.c", false));
    assert!(!valid_bundle_path("src/.eNv-secret/bridge.c", false));
    assert!(!valid_bundle_path("include/", true));

    static NEXT_TEST: AtomicU64 = AtomicU64::new(0);
    let id = NEXT_TEST.fetch_add(1, Ordering::Relaxed);
    let root = std::env::temp_dir().join(format!("qq-env-tree-{}-{id}", std::process::id()));
    fs::create_dir_all(&root).unwrap();
    fs::write(root.join("qq.toml"), "name = 'env-tree'\n").unwrap();
    let before = crate::cli::pkg_tree::hash_package(&root).unwrap();
    fs::write(root.join(".ENV-canary"), "private\n").unwrap();
    let after = crate::cli::pkg_tree::hash_package(&root).unwrap();
    assert_ne!(before, after);
    fs::remove_dir_all(root).unwrap();
}
