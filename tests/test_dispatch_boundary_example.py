import json
from pathlib import Path
import subprocess
import sys


def test_documented_dispatch_demo_runs_without_a_checkout_working_directory(tmp_path):
    script = Path(__file__).resolve().parents[1] / "examples" / "dispatch_boundary.py"
    completed = subprocess.run(
        [sys.executable, str(script)], cwd=tmp_path, check=True, capture_output=True,
        text=True, timeout=10,
    )
    held, late_loss, in_flight = json.loads(completed.stdout)
    assert [(row["scenario"], row["decision"], row["pnl_at_grant_cents"]) for row in (
        held, late_loss, in_flight,
    )] == [
        ("loss_before_grant", "HELD", -120),
        ("loss_after_grant", "GRANTED", 0),
        ("loss_during_fake_call", "GRANTED", 0),
    ]
    assert held["fake_adapter_ids"] == []
    assert late_loss["fake_adapter_ids"] == in_flight["fake_adapter_ids"] == ["synthetic-order-01"]
    assert all(row["retry_kept_original_id"] and row["final_pnl_cents"] == -120 for row in (
        held, late_loss, in_flight,
    ))
