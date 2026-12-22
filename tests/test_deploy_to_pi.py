"""Integration tests for scripts/deploy_to_pi.sh.

Uses PATH-override fake binaries (tests/fake_bin/*) to simulate ssh/scp/
curl/gh/git responses. Each fake reads its behavior from env vars set
per-test and logs its invocations to a file the test can inspect.
"""

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "deploy_to_pi.sh"
FAKE_BIN = REPO / "tests" / "fake_bin"


def _run(env=None, args=None):
    """Run deploy_to_pi.sh with fake_bin on PATH. Returns CompletedProcess."""
    full_env = {**os.environ}
    full_env["PATH"] = f"{FAKE_BIN}:{full_env['PATH']}"
    if env:
        full_env.update(env)
    return subprocess.run(
        ["bash", str(SCRIPT), *(args or [])],
        cwd=REPO,
        env=full_env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _diag(r):
    return f"rc={r.returncode}\n--- stdout ---\n{r.stdout}\n--- stderr ---\n{r.stderr}"


def _matching_pi_cfg():
    """Build a Pi printer.cfg whose body matches repo's body + a fake SAVE_CONFIG tail."""
    marker = "#*# <---------------------- SAVE_CONFIG ---------------------->"
    body = (REPO / "config" / "printer.cfg").read_text().split(marker)[0]
    return body + marker + "\n#*# [heater_bed]\n#*# control = pid\n"


@pytest.fixture
def fake_log(tmp_path):
    """A temp file the fakes append their invocations to.

    Tests inject this into `_run(env=...)` via FAKE_LOG_DIR and inspect
    the resulting log to verify which calls the script made.
    """
    log_path = tmp_path / "fake_invocations.log"
    log_path.touch()
    return log_path


def test_aborts_when_not_on_main():
    """Smoke test: with fake git reporting we're on a feat branch, abort."""
    r = _run(env={"FAKE_GIT_BRANCH": "feat/something"})
    assert r.returncode == 1, _diag(r)
    assert "refuses to run from 'feat/something'" in r.stderr, _diag(r)


def test_aborts_when_tree_dirty_unstaged():
    """Working tree has unstaged changes -> abort."""
    r = _run(env={"FAKE_GIT_DIRTY": "1"})
    assert r.returncode == 1, _diag(r)
    assert "not clean" in r.stderr, _diag(r)


def test_aborts_when_tree_dirty_staged():
    """Working tree has staged changes -> abort."""
    r = _run(env={"FAKE_GIT_CACHED_DIRTY": "1"})
    assert r.returncode == 1, _diag(r)
    assert "not clean" in r.stderr, _diag(r)


def test_aborts_when_local_ahead_of_origin():
    """Local main diverges from origin/main -> abort."""
    r = _run(
        env={
            "FAKE_GIT_LOCAL_SHA": "aaaa1111",
            "FAKE_GIT_REMOTE_SHA": "bbbb2222",
        }
    )
    assert r.returncode == 1, _diag(r)
    assert "not in sync with origin/main" in r.stderr, _diag(r)


def test_aborts_when_ssh_unreachable():
    """Pi unreachable via keyed SSH -> abort."""
    r = _run(env={"FAKE_SSH_REACHABLE": "0"})
    assert r.returncode == 1, _diag(r)
    assert "can't reach" in r.stderr, _diag(r)


def test_aborts_when_ci_red():
    r = _run(env={"FAKE_GH_RESPONSE": "failure"})
    assert r.returncode == 1, _diag(r)
    assert "CI not green" in r.stderr, _diag(r)


def test_aborts_when_ci_missing():
    r = _run(env={"FAKE_GH_RESPONSE": "none"})
    assert r.returncode == 1, _diag(r)
    assert "CI not green" in r.stderr, _diag(r)


def test_ci_skipped_counts_as_pass(fake_log):
    """Klippy parse + smoke is intentionally skipped today (Open Investigation #7)."""
    r = _run(
        env={
            "FAKE_GH_RESPONSE": "skipped",
            "FAKE_LOG_DIR": str(fake_log),
            "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        }
    )
    # CI gate must NOT have been the reason for any non-zero exit.
    assert "CI not green" not in r.stderr, _diag(r)
    # The gate WAS exercised: fake gh was invoked.
    log = fake_log.read_text()
    assert "gh run list" in log, log


def test_aborts_when_ci_in_progress(fake_log):
    """Run still in progress: status=in_progress, conclusion="". Should refuse."""
    env = {
        "FAKE_GH_RESPONSE": "in_progress",
        "FAKE_LOG_DIR": str(fake_log),
    }
    r = _run(env=env)
    assert r.returncode == 1, _diag(r)
    assert "is in_progress" in r.stderr, _diag(r)


def test_aborts_when_ci_response_malformed():
    """gh schema change breaks the headSha/status/conclusion shape."""
    r = _run(env={"FAKE_GH_RESPONSE": "malformed"})
    assert r.returncode == 1, _diag(r)
    assert "could not parse latest CI run" in r.stderr, _diag(r)


def test_aborts_when_ci_run_is_for_different_commit():
    """gh returns a run for a different commit than HEAD (CI hasn't dispatched yet)."""
    r = _run(env={"FAKE_GH_RESPONSE": "stale"})
    assert r.returncode == 1, _diag(r)
    assert "not HEAD" in r.stderr, _diag(r)


def test_aborts_when_moonraker_unreachable():
    r = _run(env={"FAKE_MOONRAKER_REACHABLE": "0"})
    assert r.returncode == 1, _diag(r)
    assert "Moonraker not reachable" in r.stderr, _diag(r)


def test_aborts_when_printer_printing():
    r = _run(
        env={
            "FAKE_PRINT_STATS_JSON": '{"result":{"status":{"print_stats":{"state":"printing"}}}}',
        }
    )
    assert r.returncode == 1, _diag(r)
    assert "printer is not idle" in r.stderr.lower(), _diag(r)


def test_aborts_when_printer_paused():
    r = _run(
        env={
            "FAKE_PRINT_STATS_JSON": '{"result":{"status":{"print_stats":{"state":"paused"}}}}',
        }
    )
    assert r.returncode == 1, _diag(r)
    assert "printer is not idle" in r.stderr.lower(), _diag(r)


def test_allows_deploy_when_print_complete(fake_log):
    """Klipper holds 'complete' after a normal print (it never auto-returns to
    'standby'), so the idle gate must treat it as deployable, not busy. A clean
    dry-run must reach rc=0 without the idle gate firing."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "FAKE_PRINT_STATS_JSON": '{"result":{"status":{"print_stats":{"state":"complete"}}}}',
    }
    r = _run(env=env, args=["--dry-run"])
    assert r.returncode == 0, _diag(r)
    assert "printer is not idle" not in r.stderr.lower(), _diag(r)


def test_allows_deploy_when_print_cancelled(fake_log):
    """A cancelled print is likewise a terminal/idle state, not busy."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "FAKE_PRINT_STATS_JSON": '{"result":{"status":{"print_stats":{"state":"cancelled"}}}}',
    }
    r = _run(env=env, args=["--dry-run"])
    assert r.returncode == 0, _diag(r)
    assert "printer is not idle" not in r.stderr.lower(), _diag(r)


def test_allows_deploy_when_print_error(fake_log):
    """A Klipper print 'error' state is deployable on purpose: pushing a config
    fix + restart is a common reason to deploy out of an errored state."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "FAKE_PRINT_STATS_JSON": '{"result":{"status":{"print_stats":{"state":"error"}}}}',
    }
    r = _run(env=env, args=["--dry-run"])
    assert r.returncode == 0, _diag(r)
    assert "printer is not idle" not in r.stderr.lower(), _diag(r)


def test_aborts_when_print_stats_malformed():
    """Moonraker returns JSON without the expected key path -- defensive fallback."""
    r = _run(env={"FAKE_PRINT_STATS_JSON": '{"result":{"status":{}}}'})
    assert r.returncode == 1, _diag(r)
    assert "could not parse print_stats" in r.stderr.lower(), _diag(r)


def test_aborts_when_pi_has_drift():
    """Pi's printer.cfg body differs from origin/main's body."""
    fake_pi_cfg = (
        "[printer]\n"
        "max_velocity: 999   # someone-edited-on-pi\n"
        "\n"
        "#*# <---------------------- SAVE_CONFIG ---------------------->\n"
        "#*# [heater_bed]\n"
    )
    r = _run(env={"FAKE_PI_PRINTER_CFG": fake_pi_cfg})
    assert r.returncode == 1, _diag(r)
    combined = (r.stderr + r.stdout).lower()
    assert "drift" in combined or "sync-from-pi" in combined, _diag(r)


def test_drift_gate_passes_when_pi_matches_repo():
    """Pi's printer.cfg body matches origin/main's body — gate passes."""
    r = _run(env={"FAKE_PI_PRINTER_CFG": _matching_pi_cfg()})
    # Drift gate must not be the reason for any non-zero exit.
    assert "drift" not in r.stderr.lower(), _diag(r)
    assert "sync-from-pi" not in r.stderr.lower(), _diag(r)


def test_drift_gate_ignores_whitespace_only_differences():
    """Mainsail saves with trailing whitespace pre-commit strips here.

    The gate's intent is semantic drift, not whitespace round-trip noise.
    """
    marker = "#*# <---------------------- SAVE_CONFIG ---------------------->"
    body = (REPO / "config" / "printer.cfg").read_text().split(marker)[0]
    # Add trailing whitespace to most lines, like Mainsail does.
    body_with_ws = "\n".join(
        line + "   \t" if line.strip() else line for line in body.split("\n")
    )
    fake_pi_cfg = body_with_ws + marker + "\n#*# [heater_bed]\n"
    r = _run(env={"FAKE_PI_PRINTER_CFG": fake_pi_cfg})
    assert "drift" not in r.stderr.lower(), _diag(r)
    assert "sync-from-pi" not in r.stderr.lower(), _diag(r)


# ─────────────────────────────────────────────────────────────────────────
# Marker-aware drift gate (issue #19)
# ─────────────────────────────────────────────────────────────────────────


def test_drift_gate_passes_when_pi_matches_last_deploy_even_if_repo_ahead():
    """The whole point of the gate fix: repo-ahead drift is OK.

    Scenario: Pi has whatever was last deployed (matches last-deploy SHA's
    printer.cfg). Repo HEAD has new changes since that deploy. Without the
    fix, the gate fires (Pi != repo HEAD). With the fix, the gate compares
    Pi vs `git show <last-deploy-sha>:config/printer.cfg` — match — pass.
    """
    marker = "#*# <---------------------- SAVE_CONFIG ---------------------->"
    old_deployed_body = "[printer]\nmax_velocity: 450\n# previous content\n"
    # Pi matches the OLD deployed body (it was deployed but no Mainsail edits since).
    fake_pi_cfg = old_deployed_body + marker + "\n#*# [heater_bed]\n"
    r = _run(
        env={
            "FAKE_PI_PRINTER_CFG": fake_pi_cfg,
            "FAKE_LAST_DEPLOY_SHA": "abcd1234",
            "FAKE_LAST_DEPLOY_PRINTER_CFG": old_deployed_body,
            "FAKE_GIT_DIFF_FILES": "config/macros/macros.cfg",
            "READY_POLL_INTERVAL": "0",
            "READY_POLL_MAX": "3",
        }
    )
    # Drift gate must not fire — repo-ahead drift is the intended state.
    assert "Pi printer.cfg body has drifted" not in r.stderr, _diag(r)


def test_drift_gate_fires_when_pi_diverges_from_last_deploy():
    """Pi-ahead drift (real risk): someone edited the Pi-side printer.cfg
    after last deploy. The gate should catch that even if repo HEAD also
    moved on (we don't know if Pi's edits are captured upstream).
    """
    marker = "#*# <---------------------- SAVE_CONFIG ---------------------->"
    old_deployed_body = "[printer]\nmax_velocity: 450\n"
    # Pi has UNSYNCED edits (max_velocity changed via Mainsail).
    fake_pi_cfg = (
        ("[printer]\nmax_velocity: 999   # someone-edited-on-pi\n")
        + marker
        + "\n#*# [heater_bed]\n"
    )
    r = _run(
        env={
            "FAKE_PI_PRINTER_CFG": fake_pi_cfg,
            "FAKE_LAST_DEPLOY_SHA": "abcd1234",
            "FAKE_LAST_DEPLOY_PRINTER_CFG": old_deployed_body,
        }
    )
    assert r.returncode == 1, _diag(r)
    assert "drifted from the last-deployed commit" in r.stderr, _diag(r)


def test_drift_gate_falls_back_to_repo_compare_when_marker_unresolvable():
    """If the marker SHA isn't in git history (corrupt marker / different
    repo / fresh deploy), fall back to the conservative repo-HEAD comparison.
    """
    r = _run(
        env={
            "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
            "FAKE_LAST_DEPLOY_SHA": "deadbeef",
            "FAKE_GIT_SHOW_ERROR": "1",  # git show <sha> fails
        }
    )
    # Pi matches repo HEAD → fallback path passes.
    assert "Pi printer.cfg body has drifted" not in r.stderr, _diag(r)
    # WARN should be emitted noting the fallback (unresolved-SHA path).
    assert "not in git history" in r.stderr, _diag(r)


def test_drift_gate_refuses_when_reference_body_empty_after_strip():
    """git show succeeds with content that's ONLY the SAVE_CONFIG marker
    (or is empty). After stripping SAVE_CONFIG, reference_body is empty;
    refuse unless --force (fail-closed).
    """
    marker = "#*# <---------------------- SAVE_CONFIG ---------------------->"
    # Pi has only SAVE_CONFIG (no body) and FAKE_LAST_DEPLOY_PRINTER_CFG
    # also has only SAVE_CONFIG → reference_body is empty after strip.
    only_save_config = marker + "\n#*# [heater_bed]\n"
    r = _run(
        env={
            "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
            "FAKE_LAST_DEPLOY_SHA": "abcd1234",
            "FAKE_LAST_DEPLOY_PRINTER_CFG": only_save_config,
        }
    )
    # Must refuse — can't verify Pi state when reference body is empty.
    assert r.returncode == 1, _diag(r)
    assert "cannot verify Pi state" in r.stderr, _diag(r)


# ---------------------------------------------------------------------------
# Extended (#105): drift detection covers ALL deployed files, not just printer.cfg
# ---------------------------------------------------------------------------


def _common_drift_env(extra=None):
    """Env that gets the script through preflight to the drift-all check."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LAST_DEPLOY_SHA": "abcd1234",
        "FAKE_LAST_DEPLOY_PRINTER_CFG": _matching_pi_cfg(),  # body matches → printer.cfg passes
    }
    if extra:
        env.update(extra)
    return env


def _build_marker_tar(tmp_path, files):
    """Build a tar at tmp_path/marker.tar containing config/<path>:<content>.

    Returns (tar_path, {path: sha256_hex}).
    Each file's sha256 is computed against the EXACT bytes that go into the tar.
    """
    import hashlib
    import tarfile

    tar_path = tmp_path / "marker.tar"
    hashes = {}
    with tarfile.open(tar_path, "w") as tf:
        for path, content in files.items():
            content_bytes = content.encode() if isinstance(content, str) else content
            hashes[path] = hashlib.sha256(content_bytes).hexdigest()
            file_path = tmp_path / "stage" / "config" / path
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_bytes(content_bytes)
            tf.add(file_path, arcname=f"config/{path}")
    return tar_path, hashes


def _pi_hash_block(hashes):
    """Format a {path: hex} dict as the `sha256sum` output the fake_ssh emits.

    Real `sha256sum` output is `<hex>  <path>` (two spaces). The deploy script's
    sed strips a leading `./` from each path; we emit the post-sed form so tests
    match what the script consumes.
    """
    return "\n".join(f"{h}  {p}" for p, h in sorted(hashes.items()))


def test_drift_all_gate_passes_when_pi_matches_marker(tmp_path):
    """Pi reports the SAME hashes as the marker snapshot → no drift, proceed."""
    files = {"mmu/base/mmu_parameters.cfg": "toolhead_ooze_reduction: 0\n"}
    tar_path, hashes = _build_marker_tar(tmp_path, files)
    r = _run(
        env=_common_drift_env(
            {
                "FAKE_MARKER_TAR_PATH": str(tar_path),
                "FAKE_PI_FILE_HASHES": _pi_hash_block(hashes),
            }
        ),
    )
    assert "Pi has changes the repo doesn't know about" not in r.stderr, _diag(r)
    assert r.returncode in (0, 2, 3, 4), _diag(r)


def test_drift_all_gate_fires_when_pi_has_modified_file(tmp_path):
    """Pi's hash for a tracked file differs from the marker snapshot's hash."""
    files = {"mmu/base/mmu_parameters.cfg": "toolhead_ooze_reduction: 0\n"}
    tar_path, _ = _build_marker_tar(tmp_path, files)
    # Pi reports a different hash for the same path
    pi_block = "0000000000000000000000000000000000000000000000000000000000000000  mmu/base/mmu_parameters.cfg"
    r = _run(
        env=_common_drift_env(
            {
                "FAKE_MARKER_TAR_PATH": str(tar_path),
                "FAKE_PI_FILE_HASHES": pi_block,
            }
        ),
    )
    assert r.returncode == 1, _diag(r)
    assert "Pi has uncommitted edits the repo doesn't know about" in r.stderr, _diag(r)
    assert "mmu/base/mmu_parameters.cfg" in r.stderr, _diag(r)
    assert "pi-drift-capture-" in r.stderr, _diag(r)
    assert "--force" in r.stderr, _diag(r)


def test_drift_all_gate_lists_all_drifted_files(tmp_path):
    """Three files in marker; all three differ on Pi → all three reported."""
    files = {
        "mmu/base/mmu_parameters.cfg": "ooze: 0\n",
        "eddy.cfg": "reg_drive_current: 15\n",
        "macros/macros.cfg": "# macros\n",
    }
    tar_path, _ = _build_marker_tar(tmp_path, files)
    pi_block = "\n".join(
        f"11111111111111111111111111111111111111111111111111111111{i:08x}  {p}"
        for i, p in enumerate(files)
    )
    r = _run(
        env=_common_drift_env(
            {
                "FAKE_MARKER_TAR_PATH": str(tar_path),
                "FAKE_PI_FILE_HASHES": pi_block,
            }
        ),
    )
    assert r.returncode == 1, _diag(r)
    for p in files:
        assert p in r.stderr, _diag(r)


def test_drift_all_gate_bypassed_by_force(fake_log, tmp_path):
    """--force overrides the drift-all gate; capture happens and deploy proceeds."""
    files = {"mmu/base/mmu_parameters.cfg": "ooze: 0\n"}
    tar_path, _ = _build_marker_tar(tmp_path, files)
    pi_block = "ff00ff00ff00ff00ff00ff00ff00ff00ff00ff00ff00ff00ff00ff00ff00ff00  mmu/base/mmu_parameters.cfg"
    r = _run(
        env=_common_drift_env(
            {
                "FAKE_MARKER_TAR_PATH": str(tar_path),
                "FAKE_PI_FILE_HASHES": pi_block,
                "FAKE_LOG_DIR": str(fake_log),
            }
        ),
        args=["--yes", "--force"],
    )
    # Capture branch must have been created (--force still captures first)
    assert "pi-drift-capture-" in r.stderr, _diag(r)
    assert "--force: proceeding" in r.stderr, _diag(r)
    # Deploy must have proceeded
    assert r.returncode in (0, 2, 3, 4), _diag(r)
    log_contents = fake_log.read_text()
    assert "rsync -av --delete" in log_contents, log_contents


def _repo_file_hash(path):
    import hashlib

    return hashlib.sha256((REPO / "config" / path).read_bytes()).hexdigest()


def test_drift_all_gate_skips_pi_edits_already_in_repo(tmp_path, fake_log):
    """Pi differs from the marker but matches the repo → already synced, not drift.

    Real case (2026-10-23): servo/sonar edits made on the Pi after the last
    deploy were synced back into main by PR. Capturing them made an empty
    commit, which aborted every deploy (even --dry-run and --force).
    """
    files = {"eddy.cfg": "stale marker content\n"}
    tar_path, _ = _build_marker_tar(tmp_path, files)
    pi_block = _pi_hash_block({"eddy.cfg": _repo_file_hash("eddy.cfg")})
    r = _run(
        env=_common_drift_env(
            {
                "FAKE_MARKER_TAR_PATH": str(tar_path),
                "FAKE_PI_FILE_HASHES": pi_block,
                "FAKE_LOG_DIR": str(fake_log),
            }
        ),
        args=["--yes"],
    )
    assert r.returncode in (0, 2, 3, 4), _diag(r)
    assert "Pi has uncommitted edits" not in r.stderr, _diag(r)
    assert "already in the repo" in r.stderr and "eddy.cfg" in r.stderr, _diag(r)
    log = fake_log.read_text()
    assert "pi-drift-capture-" not in log, log
    assert "rsync -av --delete" in log, log


def test_drift_all_gate_dry_run_with_only_synced_files(tmp_path, fake_log):
    """The live 2026-10-23 failure: --dry-run with only already-synced drift."""
    files = {"eddy.cfg": "stale\n"}
    tar_path, _ = _build_marker_tar(tmp_path, files)
    pi_block = _pi_hash_block({"eddy.cfg": _repo_file_hash("eddy.cfg")})
    r = _run(
        env=_common_drift_env(
            {
                "FAKE_MARKER_TAR_PATH": str(tar_path),
                "FAKE_PI_FILE_HASHES": pi_block,
                "FAKE_LOG_DIR": str(fake_log),
            }
        ),
        args=["--dry-run"],
    )
    assert r.returncode == 0, _diag(r)
    assert "already in the repo" in r.stderr, _diag(r)
    log = fake_log.read_text()
    assert "pi-drift-capture-" not in log and "git commit" not in log, log


def test_drift_all_gate_captures_file_deleted_from_repo(tmp_path, fake_log):
    """File in the marker and on the Pi but gone from the repo → still drift."""
    files = {"gone_from_repo.cfg": "stale\n"}
    tar_path, _ = _build_marker_tar(tmp_path, files)
    pi_block = _pi_hash_block({"gone_from_repo.cfg": "00" * 32})
    r = _run(
        env=_common_drift_env(
            {
                "FAKE_MARKER_TAR_PATH": str(tar_path),
                "FAKE_PI_FILE_HASHES": pi_block,
                "FAKE_LOG_DIR": str(fake_log),
            }
        )
    )
    assert r.returncode == 1, _diag(r)
    assert "Pi has uncommitted edits" in r.stderr, _diag(r)
    assert "gone_from_repo.cfg" in r.stderr, _diag(r)


def test_drift_all_gate_still_captures_real_drift_alongside_synced(tmp_path, fake_log):
    """One synced file + one genuinely Pi-only edit → only the real one is captured."""
    files = {"eddy.cfg": "stale\n", "toolhead.cfg": "stale\n"}
    tar_path, _ = _build_marker_tar(tmp_path, files)
    pi_block = _pi_hash_block(
        {"eddy.cfg": _repo_file_hash("eddy.cfg"), "toolhead.cfg": "00" * 32}
    )
    r = _run(
        env=_common_drift_env(
            {
                "FAKE_MARKER_TAR_PATH": str(tar_path),
                "FAKE_PI_FILE_HASHES": pi_block,
                "FAKE_LOG_DIR": str(fake_log),
            }
        )
    )
    assert r.returncode == 1, _diag(r)
    assert "Pi has uncommitted edits" in r.stderr, _diag(r)
    log = fake_log.read_text()
    assert "toolhead.cfg" in log and "git commit" in log, log
    scp_lines = [ln for ln in log.splitlines() if ln.startswith("scp")]
    assert not any("eddy.cfg" in ln for ln in scp_lines), log


def test_drift_all_gate_captures_untracked_copy_matching_pi(tmp_path, fake_log):
    """Pi file matches a local copy that is NOT tracked at HEAD → still drift.

    E.g. a PR git-rm'd the file, then /sync-from-pi restored the Pi's edited
    copy as an untracked file. The clean-tree preflight ignores untracked
    files, so only comparing against the HEAD blob keeps this edit captured.
    """
    files = {"eddy.cfg": "stale\n"}
    tar_path, _ = _build_marker_tar(tmp_path, files)
    pi_block = _pi_hash_block({"eddy.cfg": _repo_file_hash("eddy.cfg")})
    r = _run(
        env=_common_drift_env(
            {
                "FAKE_MARKER_TAR_PATH": str(tar_path),
                "FAKE_PI_FILE_HASHES": pi_block,
                "FAKE_GIT_HEAD_MISSING": "eddy.cfg",
                "FAKE_LOG_DIR": str(fake_log),
            }
        )
    )
    assert r.returncode == 1, _diag(r)
    assert "already in the repo" not in r.stderr, _diag(r)
    assert "Pi has uncommitted edits" in r.stderr, _diag(r)
    assert "git checkout -b pi-drift-capture-" in fake_log.read_text()


def test_drift_all_gate_synced_files_recorded_in_deploy_log(tmp_path, fake_log):
    """The 'already synced' decision lands in the Pi deploy log, not just stderr."""
    files = {"eddy.cfg": "stale\n"}
    tar_path, _ = _build_marker_tar(tmp_path, files)
    pi_block = _pi_hash_block({"eddy.cfg": _repo_file_hash("eddy.cfg")})
    _run(
        env=_common_drift_env(
            {
                "FAKE_MARKER_TAR_PATH": str(tar_path),
                "FAKE_PI_FILE_HASHES": pi_block,
                "FAKE_LOG_DIR": str(fake_log),
            }
        ),
        args=["--yes"],
    )
    assert "synced:eddy.cfg" in fake_log.read_text()


def test_drift_all_refuses_when_marker_unknown_to_git():
    """Marker SHA exists on Pi but isn't in local git → refuse (fail closed)."""
    r = _run(
        env=_common_drift_env({"FAKE_GIT_MARKER_KNOWN": "0"}),
    )
    assert r.returncode == 1, _diag(r)
    assert "cannot verify Pi state" in r.stderr, _diag(r)


def test_drift_all_refuses_when_git_archive_fails():
    """git archive fails (corrupt history) → refuse (fail closed)."""
    r = _run(
        env=_common_drift_env({"FAKE_GIT_ARCHIVE_OK": "0"}),
    )
    assert r.returncode == 1, _diag(r)
    assert "cannot verify Pi state" in r.stderr, _diag(r)


def test_adxl_results_in_rsync_excludes(fake_log):
    """Closes #101: /adxl_results/ must be in the rsync exclude list to avoid
    --delete nuking the input_shaper / chopper-resonance-tuner output dir."""
    r = _run(
        env=_common_drift_env({"FAKE_LOG_DIR": str(fake_log)}),
        args=["--yes"],
    )
    log_contents = fake_log.read_text()
    # Both the dry-run preview AND the real rsync should have the exclude
    assert "--exclude=/adxl_results/" in log_contents, (
        f"adxl_results exclude missing from rsync calls.\nrc={r.returncode}\n"
        f"--- log ---\n{log_contents}\n--- stderr ---\n{r.stderr}"
    )


def test_happy_hare_upgrade_backups_in_rsync_excludes(fake_log):
    """Pi-only state that --delete must not remove: mmu.V3/ (HH v3→v4 backup
    incl. its mmu_vars.cfg calibration), the HH installer's .old-<timestamp>
    backups (in HH-backups/ since v4.3), and ShakeTune_results/ (Shake&Tune graphs)."""
    r = _run(
        env=_common_drift_env({"FAKE_LOG_DIR": str(fake_log)}),
        args=["--yes"],
    )
    log_contents = fake_log.read_text()
    for exclude in (
        "--exclude=/mmu.V3/",
        "--exclude=/HH-backups/",
        "--exclude=/*.old-[0-9]*",
        "--exclude=/ShakeTune_results/",
    ):
        assert exclude in log_contents, (
            f"{exclude} missing from rsync calls.\nrc={r.returncode}\n"
            f"--- log ---\n{log_contents}\n--- stderr ---\n{r.stderr}"
        )


def test_chooses_firmware_restart_on_non_macro_change(fake_log):
    """A non-macro/non-archive file in the diff routes to firmware_restart."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LAST_DEPLOY_SHA": "abcd1234",
        "FAKE_GIT_DIFF_FILES": "config/eddy.cfg",
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
    }
    r = _run(env=env)
    assert r.returncode == 0, _diag(r)
    log = fake_log.read_text()
    assert "/printer/firmware_restart" in log, log
    assert "/printer/restart" not in log.replace("/printer/firmware_restart", ""), log


def test_chooses_soft_restart_on_macro_only_change(fake_log):
    """Macro-only diff routes to a soft `restart` (not firmware_restart)."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LAST_DEPLOY_SHA": "abcd1234",
        "FAKE_GIT_DIFF_FILES": "config/macros/macros.cfg",
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
    }
    r = _run(env=env)
    assert r.returncode == 0, _diag(r)
    log = fake_log.read_text()
    # Soft restart endpoint must be hit; firmware_restart must NOT.
    assert "/printer/restart" in log, log
    assert "/printer/firmware_restart" not in log, log


def test_corrupt_deploy_marker_defaults_to_firmware_restart(fake_log):
    """Unrecognized marker SHA -> git diff fails -> firmware_restart default."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LAST_DEPLOY_SHA": "deadbeef",
        "FAKE_GIT_DIFF_ERROR": "1",
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
    }
    r = _run(env=env)
    assert r.returncode == 0, _diag(r)
    # User must be warned that we fell back to fresh-deploy treatment.
    assert "not in git history" in r.stderr, _diag(r)
    # And the safe restart kind must have been chosen.
    log = fake_log.read_text()
    assert "/printer/firmware_restart" in log, log


def test_succeeds_when_klipper_returns_ready(fake_log):
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_PRINTER_INFO_JSON": '{"result":{"state":"ready","state_message":"Printer is ready"}}',
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
    }
    r = _run(env=env)
    assert r.returncode == 0, _diag(r)
    assert "state=ready" in r.stdout, _diag(r)


def test_fails_when_klipper_never_returns_ready(fake_log):
    """Klipper stays in 'startup' state past the poll deadline -> exit 3."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_PRINTER_INFO_JSON": '{"result":{"state":"startup","state_message":"still starting"}}',
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "2",
    }
    r = _run(env=env)
    assert r.returncode == 3, _diag(r)
    assert "did not reach 'ready'" in r.stderr, _diag(r)


def test_fails_when_klipper_returns_error(fake_log):
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_PRINTER_INFO_JSON": '{"result":{"state":"error","state_message":"Invalid pin description"}}',
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
    }
    r = _run(env=env)
    assert r.returncode == 3, _diag(r)
    assert "Invalid pin description" in r.stderr, _diag(r)


def test_dry_run_touches_nothing_on_pi(fake_log):
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
    }
    r = _run(env=env, args=["--dry-run"])
    assert r.returncode == 0, _diag(r)
    log_contents = fake_log.read_text() if fake_log.exists() else ""
    # Plan summary should be printed even in dry-run mode
    assert "--dry-run" in r.stdout.lower() or "dry-run" in r.stdout.lower(), _diag(r)
    # But no rsync/scp invocations should have hit the (fake) Pi
    assert "rsync " not in log_contents, log_contents
    assert "scp " not in log_contents, log_contents
    # And the "Deploy complete" message must not appear in --dry-run output
    assert "Deploy complete" not in r.stdout, _diag(r)


def test_yes_flag_skips_confirmation(fake_log):
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
    }
    r = _run(env=env, args=["--yes"])
    assert r.returncode == 0, _diag(r)
    # Prove the --yes branch was taken, not just the non-TTY auto-confirm fallback.
    assert "--yes given" in r.stdout, _diag(r)


def test_exit_code_2_on_mid_flight_restart_failure(fake_log):
    """Moonraker restart call fails -> exit 2 (mid-flight, not precondition)."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "FAKE_RESTART_OK": "0",
    }
    r = _run(env=env, args=["--yes"])
    assert r.returncode == 2, _diag(r)
    assert "Moonraker restart call failed" in r.stderr, _diag(r)


def test_exit_code_2_on_rsync_failure(fake_log):
    """rsync fails partway through -> exit 2 with mid-deploy message."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "FAKE_RSYNC_OK": "0",
    }
    r = _run(env=env, args=["--yes"])
    assert r.returncode == 2, _diag(r)
    assert "rsync failed mid-deploy" in r.stderr, _diag(r)


def test_exit_code_2_on_scp_failure(fake_log):
    """scp of staged printer.cfg fails -> exit 2."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "FAKE_SCP_OK": "0",
    }
    r = _run(env=env, args=["--yes"])
    assert r.returncode == 2, _diag(r)
    assert "scp of staged printer.cfg failed" in r.stderr, _diag(r)


def test_exit_code_2_on_marker_write_failure(fake_log):
    """ssh write of .last-deploy-sha fails -> exit 2."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "FAKE_MARKER_WRITE_OK": "0",
    }
    r = _run(env=env, args=["--yes"])
    assert r.returncode == 2, _diag(r)
    assert "failed to write deploy marker" in r.stderr, _diag(r)


def test_deploy_excludes_noise_files(fake_log, tmp_path):
    """rsync source is config/ — firmware/ and archive/ must be excluded, printer.cfg handled separately."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
    }
    r = _run(env=env, args=["--yes"])
    assert r.returncode == 0, _diag(r)
    log = fake_log.read_text()
    # Inside config/ these three paths must always be excluded
    assert "--exclude=/firmware/" in log, log
    assert "--exclude=/archive/" in log, log
    assert "--exclude=/printer.cfg" in log, log


def test_aborts_when_pi_symlink_discovery_fails():
    """ssh/find failure must hard-fail, not silently deploy without excludes.

    Falling back to "no excludes" would destructively overwrite every
    symlink under ~/printer_data/config/ — exactly what discover_pi_symlinks
    exists to prevent.
    """
    r = _run(env={"FAKE_SSH_FIND_OK": "0", "FAKE_PI_PRINTER_CFG": _matching_pi_cfg()})
    assert r.returncode == 1, _diag(r)
    assert "could not discover Pi-side symlinks" in r.stderr, _diag(r)


def test_deploy_excludes_pi_side_symlinks(fake_log):
    """Symlinks discovered on the Pi must be added to rsync excludes."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "FAKE_PI_SYMLINKS": "mmu/base/mmu_cut_tip.cfg\nmainsail.cfg\nmmu/base/some_new_symlink.cfg",
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
    }
    r = _run(env=env, args=["--yes"])
    assert r.returncode == 0, _diag(r)
    log = fake_log.read_text()
    assert "--exclude=/mmu/base/mmu_cut_tip.cfg" in log, log
    assert "--exclude=/mainsail.cfg" in log, log
    # Pi symlinks that don't appear in any static list (drift-resistant)
    assert "--exclude=/mmu/base/some_new_symlink.cfg" in log, log


def test_deploy_uses_delete_flag(fake_log):
    """rsync must run with --delete so files removed from the repo
    (or never deployed by us) get cleaned up on the Pi. Without --delete,
    the Pi's ~/printer_data/config/ accumulates renamed files, manual
    safety copies, log uploads, etc. forever. See #26-followup cleanup
    work — 53 such files were found before this flag was added."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
    }
    r = _run(env=env, args=["--yes"])
    assert r.returncode == 0, _diag(r)
    log = fake_log.read_text()
    # Both the real rsync AND the dry-run preview should use --delete so
    # the preview shows what would be deleted.
    assert log.count("--delete") >= 2, (
        f"expected --delete in both dry-run preview AND real rsync invocation, "
        f"got {log.count('--delete')} occurrence(s).\nlog:\n{log}"
    )


def test_deploy_protects_klipper_rotations(fake_log):
    """Klipper rotates printer.cfg into printer-YYYYMMDD_HHMMSS.cfg on every
    SAVE_CONFIG and similarly for any mmu-*.cfg. These are Pi-side rollback
    safety net — must NOT be wiped by --delete."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
    }
    r = _run(env=env, args=["--yes"])
    assert r.returncode == 0, _diag(r)
    log = fake_log.read_text()
    assert "--exclude=/printer-*.cfg" in log, log
    assert "--exclude=/mmu-*" in log, log


def test_deploy_protects_pi_managed_hidden_files(fake_log):
    """Hidden state files in ~/printer_data/config/ are written by the Pi
    side (Moonraker's .moonraker.conf.bkp, our own .last-deploy-sha) and
    must NOT be wiped by --delete. The deploy marker in particular is
    consulted by THIS script to choose restart vs firmware_restart — losing
    it on every deploy would degrade that heuristic to its safe fallback."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
    }
    r = _run(env=env, args=["--yes"])
    assert r.returncode == 0, _diag(r)
    log = fake_log.read_text()
    assert "--exclude=/.last-deploy-sha" in log, log
    assert "--exclude=/.moonraker.conf.bkp" in log, log


def test_dry_run_does_not_print_deploy_complete(fake_log):
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
    }
    r = _run(env=env, args=["--dry-run"])
    assert r.returncode == 0, _diag(r)
    assert "Deploy complete" not in r.stdout, _diag(r)


# ───────────────────────── L6 post-deploy smoke (--smoke) ─────────────────────────


def test_smoke_skipped_by_default(fake_log):
    """Without --smoke, no gcode-script POST and no smoke-banner output."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
    }
    r = _run(env=env, args=["--yes"])
    assert r.returncode == 0, _diag(r)
    log = fake_log.read_text()
    assert "printer/gcode/script" not in log, log
    assert "L6 post-deploy smoke" not in r.stdout, _diag(r)


def test_smoke_runs_when_flag_set(fake_log):
    """--smoke triggers the gcode script POST and passes when no log errors."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
        # Empty new-errors → smoke passes
        "FAKE_KLIPPY_LOG_NEW_ERRORS": "",
    }
    r = _run(env=env, args=["--yes", "--smoke"])
    assert r.returncode == 0, _diag(r)
    log = fake_log.read_text()
    assert "printer/gcode/script" in log, log
    assert "L6 post-deploy smoke" in r.stdout, _diag(r)
    assert "Smoke test passed" in r.stdout, _diag(r)


def test_smoke_fails_on_klippy_log_errors(fake_log):
    """When klippy.log shows new !! errors, deploy exits 4."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
        "FAKE_KLIPPY_LOG_NEW_ERRORS": "!! Unknown command:'MMU_HOME'",
    }
    r = _run(env=env, args=["--yes", "--smoke"])
    assert r.returncode == 4, _diag(r)
    assert "smoke FAILED" in r.stderr, _diag(r)
    assert "Unknown command" in r.stderr, _diag(r)


def test_smoke_fails_when_gcode_script_rejected(fake_log):
    """When Moonraker rejects the gcode script, deploy exits 4."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
        "FAKE_GCODE_SCRIPT_OK": "0",
        "EDDY_RETRY_SLEEP": "0",  # don't actually sleep during the eddy-flake retry path
    }
    r = _run(env=env, args=["--yes", "--smoke"])
    assert r.returncode == 4, _diag(r)
    assert "smoke FAILED" in r.stderr, _diag(r)


def test_smoke_skipped_in_dry_run(fake_log):
    """--dry-run + --smoke must NOT actually invoke the smoke step (no Pi mutation)."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
    }
    r = _run(env=env, args=["--dry-run", "--smoke"])
    assert r.returncode == 0, _diag(r)
    log = fake_log.read_text() if fake_log.exists() else ""
    assert "printer/gcode/script" not in log, log
    assert "L6 post-deploy smoke" not in r.stdout, _diag(r)


def test_smoke_aborts_when_log_rotates_midflight(fake_log):
    """If klippy.log's inode changes between snapshot and re-check,
    the log rotated mid-smoke (Klipper restart, MCU disconnect race).
    Tail offset would be meaningless against the new file — must
    abort with rc=4 rather than misreport pass/fail."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
        "FAKE_KLIPPY_LOG_INODE": "12345",
        "FAKE_KLIPPY_LOG_INODE_AFTER": "99999",  # rotated
    }
    r = _run(env=env, args=["--yes", "--smoke"])
    assert r.returncode == 4, _diag(r)
    assert "klippy.log rotated during smoke" in r.stderr, _diag(r)


def test_smoke_tails_from_snapshot_offset(fake_log):
    """The tail step must read from line `before_lines + 1`, not from line 1.
    Otherwise the smoke would flag every historical !! error as new."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
        "FAKE_KLIPPY_LOG_LINES_BEFORE": "9001",
    }
    r = _run(env=env, args=["--yes", "--smoke"])
    assert r.returncode == 0, _diag(r)
    log = fake_log.read_text()
    # The ssh-tail invocation should contain `tail -n +9002` (line N+1).
    assert "tail -n +9002" in log, log


def test_smoke_detects_tmc_error_not_in_old_whitelist(fake_log):
    """Reviewer concern: an enumerated allowlist of !! suffixes would
    silently pass TMC stepper errors. The fix matches all `^!! ` lines,
    so a TMC failure DOES get flagged."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
        "FAKE_KLIPPY_LOG_NEW_ERRORS": "!! TMC 'stepper_x' reports error: GSTAT: 00000001 reset=1(Reset)",
    }
    r = _run(env=env, args=["--yes", "--smoke"])
    assert r.returncode == 4, _diag(r)
    assert "TMC 'stepper_x'" in r.stderr, _diag(r)


def test_smoke_gcode_sequence_does_not_include_unsupported_commands():
    """Tripwire: PR #46 dropped QUERY_PROBE from the smoke sequence after a
    live deploy revealed native [probe_eddy_current] doesn't implement it
    (Moonraker returned HTTP 400 "Probe does not support QUERY_PROBE").

    Pin the current sequence so a future revert reintroducing QUERY_PROBE
    (or any other known-unsupported command) fails fast in CI instead of
    silently in production. The failure mode here was invisible until live
    deploy — the test infra mocks Moonraker, so we can't validate gcode
    semantics this way; this test asserts on the script TEXT directly.
    """
    smoke_script = (REPO / "scripts" / "printer-smoke.sh").read_text()
    # Extract the SMOKE_GCODE assignment block. The script declares the
    # sequence as a bash array (PR-fix smoke per-command POST): one
    # "<cmd>" entry per line between `SMOKE_GCODE=(` and the closing `)`.
    assert "SMOKE_GCODE=(" in smoke_script, "SMOKE_GCODE array missing"
    smoke_value_block = smoke_script.split("SMOKE_GCODE=(", 1)[1].split(")", 1)[0]
    # Strip wrapping quotes so the equality check below operates on bare
    # gcode tokens regardless of how the array entries are quoted.
    smoke_tokens = [
        tok.strip().strip("'").strip('"') for tok in smoke_value_block.split()
    ]
    # Forbid commands known not to work on this build.
    forbidden = ["QUERY_PROBE"]  # add others here if we discover more
    for cmd in forbidden:
        assert (
            cmd not in smoke_tokens
        ), f"{cmd} re-introduced into SMOKE_GCODE — see PR #46 for why this fails on hardware"


def test_smoke_first_command_retries_on_eddy_flake(fake_log):
    """The first smoke command (G28) flakes after firmware_restart because
    native [probe_eddy_current] needs the LDC1612 to settle before the
    first descend-probe is reliable. Smoke must retry once and pass if
    the retry succeeds. Memory: eddy-first-tap-flake. Issue: #65.

    Asserts:
    - rc=0 (smoke passes via retry)
    - The retry banner appears in stdout
    - /printer/gcode/script was POSTed exactly 5 times (G28×2 + 3 others),
      proving only the first command retried.
    """
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
        "FAKE_KLIPPY_LOG_NEW_ERRORS": "",
        "FAKE_GCODE_SCRIPT_FIRST_FAIL": "1",
        "EDDY_RETRY_SLEEP": "0",  # don't actually sleep in tests
    }
    r = _run(env=env, args=["--yes", "--smoke"])
    assert r.returncode == 0, _diag(r)
    assert "Retry succeeded" in r.stdout, _diag(r)
    assert "Smoke test passed" in r.stdout, _diag(r)
    log = fake_log.read_text()
    gcode_posts = log.count("printer/gcode/script")
    assert gcode_posts == 5, (
        f"expected 5 gcode/script POSTs (G28×2 retry + 3 others), got {gcode_posts}.\n"
        f"log:\n{log}"
    )


def test_smoke_fails_if_first_command_fails_twice(fake_log):
    """If both the first G28 AND the retry fail, smoke fails (rc=4).
    Distinguishes the eddy-first-tap-flake (transient) from a real
    broken G28 (persistent)."""
    env = {
        "FAKE_PI_PRINTER_CFG": _matching_pi_cfg(),
        "FAKE_LOG_DIR": str(fake_log),
        "READY_POLL_INTERVAL": "0",
        "READY_POLL_MAX": "3",
        "FAKE_GCODE_SCRIPT_OK": "0",  # ALL calls fail
        "EDDY_RETRY_SLEEP": "0",
    }
    r = _run(env=env, args=["--yes", "--smoke"])
    assert r.returncode == 4, _diag(r)
    assert "smoke FAILED" in r.stderr, _diag(r)
    assert "twice" in r.stderr, _diag(r)
    # Verify the retry was actually attempted (two POSTs against the gcode endpoint).
    log = fake_log.read_text()
    gcode_posts = log.count("printer/gcode/script")
    assert gcode_posts == 2, (
        f"expected 2 gcode/script POSTs (initial + retry), got {gcode_posts}.\n"
        f"log:\n{log}"
    )


# ---------------------------------------------------------------------------
# Fail-closed: can't-verify conditions refuse unless --force
# ---------------------------------------------------------------------------


def test_drift_all_refuses_when_marker_missing(tmp_path):
    """No .last-deploy-sha on Pi → refuse (fail closed), no rsync."""
    r = _run(env=_common_drift_env({"FAKE_LAST_DEPLOY_SHA": ""}))
    assert r.returncode == 1, _diag(r)
    assert "cannot verify Pi state" in r.stderr, _diag(r)


def test_drift_all_marker_missing_proceeds_with_force(tmp_path):
    """--force overrides the can't-verify refusal."""
    r = _run(
        env=_common_drift_env({"FAKE_LAST_DEPLOY_SHA": ""}), args=["--yes", "--force"]
    )
    assert "cannot verify Pi state" in r.stderr, _diag(r)
    assert r.returncode in (0, 2, 3, 4), _diag(r)


def test_drift_all_refuses_when_marker_sha_unknown(tmp_path):
    """Marker SHA not in git history → refuse (was: WARN + fall back)."""
    r = _run(
        env=_common_drift_env(
            {
                "FAKE_LAST_DEPLOY_SHA": "deadbeef",
                "FAKE_GIT_MARKER_KNOWN": "0",
            }
        )
    )
    assert r.returncode == 1, _diag(r)
    assert "cannot verify Pi state" in r.stderr, _diag(r)


def test_drift_captures_to_branch_then_aborts(tmp_path, fake_log):
    """Detected drift, no --force → capture to branch, commit, then abort."""
    files = {"mmu/base/mmu_parameters.cfg": "x: 0\n"}
    tar_path, _ = _build_marker_tar(tmp_path, files)
    pi_block = "00" * 32 + "  mmu/base/mmu_parameters.cfg"
    r = _run(
        env=_common_drift_env(
            {
                "FAKE_MARKER_TAR_PATH": str(tar_path),
                "FAKE_PI_FILE_HASHES": pi_block,
                "FAKE_LOG_DIR": str(fake_log),
            }
        )
    )
    assert r.returncode == 1, _diag(r)
    assert "Captured" in r.stderr and "pi-drift-capture-" in r.stderr, _diag(r)
    log = fake_log.read_text()
    assert "git checkout -b pi-drift-capture-" in log, log
    assert "scp" in log and "mmu/base/mmu_parameters.cfg" in log, log
    assert "git commit" in log, log


def test_drift_captures_then_proceeds_with_force(tmp_path, fake_log):
    """Detected drift WITH --force → capture happens AND deploy proceeds."""
    files = {"mmu/base/mmu_parameters.cfg": "x: 0\n"}
    tar_path, _ = _build_marker_tar(tmp_path, files)
    pi_block = "00" * 32 + "  mmu/base/mmu_parameters.cfg"
    r = _run(
        env=_common_drift_env(
            {
                "FAKE_MARKER_TAR_PATH": str(tar_path),
                "FAKE_PI_FILE_HASHES": pi_block,
                "FAKE_LOG_DIR": str(fake_log),
            }
        ),
        args=["--yes", "--force"],
    )
    log = fake_log.read_text()
    assert "git checkout -b pi-drift-capture-" in log, log
    assert r.returncode in (0, 2, 3, 4), _diag(r)


def test_deploy_log_written_on_success(tmp_path, fake_log):
    """A clean deploy appends a 'success' line to the Pi deploy log."""
    files = {"mmu/base/mmu_parameters.cfg": "x: 0\n"}
    tar_path, hashes = _build_marker_tar(tmp_path, files)
    _run(
        env=_common_drift_env(
            {
                "FAKE_MARKER_TAR_PATH": str(tar_path),
                "FAKE_PI_FILE_HASHES": _pi_hash_block(hashes),
                "FAKE_LOG_DIR": str(fake_log),
            }
        ),
        args=["--yes"],
    )
    log = fake_log.read_text()
    assert "deploy-to-pi.log" in log, log
    assert "success" in log, log


def test_deploy_log_written_on_cant_verify_refusal(tmp_path, fake_log):
    """A fail-closed refusal still records 'refused:cant-verify'."""
    _run(
        env=_common_drift_env(
            {
                "FAKE_LAST_DEPLOY_SHA": "",
                "FAKE_LOG_DIR": str(fake_log),
            }
        )
    )
    log = fake_log.read_text()
    assert "deploy-to-pi.log" in log and "refused:cant-verify" in log, log


def test_drift_capture_aborts_when_commit_fails(tmp_path, fake_log):
    """If committing captured Pi edits fails, abort (exit 2) before any overwrite.

    Even with --force: capture must succeed before the Pi is touched, else the
    edits would be silently lost. Asserts no rsync ran.
    """
    files = {"mmu/base/mmu_parameters.cfg": "x: 0\n"}
    tar_path, _ = _build_marker_tar(tmp_path, files)
    pi_block = "00" * 32 + "  mmu/base/mmu_parameters.cfg"
    r = _run(
        env=_common_drift_env(
            {
                "FAKE_MARKER_TAR_PATH": str(tar_path),
                "FAKE_PI_FILE_HASHES": pi_block,
                "FAKE_GIT_COMMIT_FAIL": "1",
                "FAKE_LOG_DIR": str(fake_log),
            }
        ),
        args=["--yes", "--force"],
    )
    assert r.returncode == 2, _diag(r)
    assert "failed to commit captured Pi edits" in r.stderr, _diag(r)
    log = fake_log.read_text()
    assert "rsync" not in log, log  # must NOT have proceeded to overwrite
