from __future__ import annotations

import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def build_task_diagnostic_snapshot(
    *,
    task_id: str,
    user_note: str,
    task_config: Optional[dict[str, Any]],
    bundle: Optional[dict[str, Any]],
    last_run_summary: str = "",
    purchase_log_path: Optional[Path] = None,
    pipeline_funnel: Optional[dict[str, Any]] = None,
    harvester_log_tail: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Build a compact diagnostic snapshot of a task + harvest results for cloud agent review."""
    ranked = (bundle or {}).get("ranked_offers") or []
    cps = (bundle or {}).get("canonical_products") or []
    manual_links = (bundle or {}).get("manual_links") or []

    channel_counts: dict[str, int] = {}
    for off in ranked:
        ch = str(off.get("channel") or "").strip().lower()
        if ch:
            channel_counts[ch] = channel_counts.get(ch, 0) + 1

    models_summary: list[dict[str, Any]] = []
    for cp in cps[:12]:
        models_summary.append(
            {
                "canonical_id": cp.get("canonical_id"),
                "display_name": cp.get("display_name"),
                "offers_count": cp.get("offers_count"),
                "min_landed_uah": cp.get("min_landed_uah"),
                "channels": cp.get("channels"),
            }
        )

    top_offers: list[dict[str, Any]] = []
    for off in ranked[:15]:
        lc = off.get("landed_cost") or {}
        specs = off.get("specs") or {}
        top_offers.append(
            {
                "offer_id": off.get("offer_id"),
                "canonical_id": off.get("canonical_id"),
                "channel": off.get("channel"),
                "title": str(off.get("title") or "")[:120],
                "price_raw": off.get("price_raw"),
                "currency": off.get("currency"),
                "landed_uah": lc.get("realistic_landed_uah"),
                "origin_shipping_uah": lc.get("origin_shipping_uah"),
                "shipping_estimated": bool(specs.get("shipping_estimated")),
                "customs_uah": lc.get("customs_duty_vat_uah"),
                "url": off.get("url"),
            }
        )

    compact_manual: list[dict[str, Any]] = []
    for ml in manual_links[:10]:
        compact_manual.append(
            {
                "channel": ml.get("channel"),
                "reason_status": ml.get("reason_status"),
                "direct_search_url": ml.get("direct_search_url"),
            }
        )

    purchases_count = 0
    if purchase_log_path and purchase_log_path.exists():
        try:
            pdata = json.loads(purchase_log_path.read_text(encoding="utf-8"))
            purchases_count = len(pdata.get("purchases") or [])
        except Exception:
            pass

    snapshot = {
        "report_id": f"REP-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{task_id[:16]}",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "task_id": task_id,
        "user_note": (user_note or "").strip(),
        "last_run_summary": last_run_summary,
        "task_config": task_config or {},
        "total_offers": len(ranked),
        "channel_counts": channel_counts,
        "models_summary": models_summary,
        "top_15_offers": top_offers,
        "manual_links": compact_manual,
        "purchases_logged": purchases_count,
    }
    if pipeline_funnel:
        snapshot["pipeline_funnel"] = pipeline_funnel
    if harvester_log_tail:
        snapshot["harvester_log_tail"] = list(harvester_log_tail[-25:])
    return snapshot


def append_inbox_report(inbox_path: Path, report: dict[str, Any], max_reports: int = 25) -> None:
    if inbox_path.exists():
        try:
            payload = json.loads(inbox_path.read_text(encoding="utf-8"))
        except Exception:
            payload = {"schema_version": "1.0", "reports": []}
    else:
        payload = {"schema_version": "1.0", "reports": []}
    reports = payload.setdefault("reports", [])
    reports.append(report)
    payload["reports"] = reports[-max_reports:]
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    inbox_path.parent.mkdir(parents=True, exist_ok=True)
    inbox_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def push_inbox_to_git_branch(
    repo_root: Path,
    files_to_push: list[Path],
    *,
    branch: str = "inbox/laptop",
    commit_message: str = "inbox: laptop diagnostic report",
    remote: str = "origin",
) -> tuple[bool, str]:
    """
    Push diagnostic files to a dedicated Git branch (default: `inbox/laptop`) using
    an isolated temporary GIT_INDEX_FILE so the working tree and `main` branch are
    NEVER touched, switched, or dirtied.
    """
    existing_files = [p.resolve() for p in files_to_push if p.exists()]
    if not existing_files:
        return False, "Немає файлів для відправки."

    repo_abs = repo_root.resolve()
    rel_paths: list[str] = []
    for f in existing_files:
        try:
            rel_paths.append(f.relative_to(repo_abs).as_posix())
        except ValueError:
            continue
    if not rel_paths:
        return False, "Файли знаходяться поза git-репозиторієм."

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_index = str(Path(tmpdir) / "inbox_index")
        env = {**os.environ, "GIT_INDEX_FILE": tmp_index}

        def _git(args: list[str], use_tmp_index: bool = True, timeout: int = 25) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["git", *args],
                cwd=str(repo_abs),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env if use_tmp_index else os.environ,
                timeout=timeout,
            )

        # Fetch existing inbox branch if present (ignore if branch does not exist yet)
        _git(["fetch", remote, branch], use_tmp_index=False, timeout=20)
        parent_proc = _git(["rev-parse", "--verify", f"refs/remotes/{remote}/{branch}"], use_tmp_index=False, timeout=10)
        parent_sha = parent_proc.stdout.strip() if parent_proc.returncode == 0 else ""

        # Build isolated tree containing only the inbox files
        _git(["read-tree", "--empty"], use_tmp_index=True)
        add_proc = _git(["add", "-f", "--", *rel_paths], use_tmp_index=True)
        if add_proc.returncode != 0:
            return False, (add_proc.stderr or add_proc.stdout or "git add failed").strip()[:300]

        tree_proc = _git(["write-tree"], use_tmp_index=True)
        if tree_proc.returncode != 0:
            return False, (tree_proc.stderr or tree_proc.stdout or "git write-tree failed").strip()[:300]
        tree_sha = tree_proc.stdout.strip()

        commit_cmd = ["commit-tree", tree_sha, "-m", commit_message]
        if parent_sha:
            commit_cmd.extend(["-p", parent_sha])
        commit_proc = _git(commit_cmd, use_tmp_index=True)
        if commit_proc.returncode != 0:
            return False, (commit_proc.stderr or commit_proc.stdout or "git commit-tree failed").strip()[:300]
        commit_sha = commit_proc.stdout.strip()

        push_proc = _git(["push", remote, f"{commit_sha}:refs/heads/{branch}"], use_tmp_index=False, timeout=30)
        if push_proc.returncode != 0:
            err = (push_proc.stderr or push_proc.stdout or "git push failed").strip()
            return False, err[:400]

        return True, f"{branch} ({commit_sha[:7]})"
