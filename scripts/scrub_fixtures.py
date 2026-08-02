"""Turn raw discovery payloads into committable test fixtures.

The raw responses in discovery/ contain health, biometric and account data and
are gitignored. The mappers still need testing against real response *shapes*,
so this script keeps the structure and field names while removing anything
identifying and blurring the values.

    .venv-discovery/Scripts/python.exe scripts/scrub_fixtures.py

Reads  discovery/raw/*.json
Writes tests/fixtures/garmin/*.json   (committed)

What it does:
  * drops identifiers outright (user ids, device ids, uuids, serials)
  * truncates long sample arrays -- shape is preserved, volume is not
  * jitters biometrics deterministically so they are no longer the user's, while
    staying in a plausible range so range-checks are still exercised
  * leaves structure, key names and units untouched, because those are exactly
    what the tests exist to pin down
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
RAW = REPO_ROOT / "discovery" / "raw"
OUT = REPO_ROOT / "tests" / "fixtures" / "garmin"

DROP_KEYS = {
    "userProfileId", "userProfilePK", "userProfilePk", "userId", "uuid",
    "deviceId", "primaryTrainingDevice", "recordedDevices", "samplePk",
    "userDailySummaryId", "id", "serialNumber", "macAddress", "imageUrl",
    "sleepScoreInsight", "sleepScorePersonalizedInsight", "feedbackPhrase",
    "sleepScoreFeedback", "trainingStatusFeedbackPhrase", "feedbackLong",
    "feedbackShort", "trainingBalanceFeedbackPhrase",
}

# Keys whose numeric values get jittered. Structure and magnitude survive; the
# exact personal value does not.
JITTER_KEYS = {
    "weight", "bmi", "bodyFat", "bodyWater", "boneMass", "muscleMass",
    "restingHeartRate", "minHeartRate", "maxHeartRate", "avgHeartRate",
    "averageSpO2Value", "avgOvernightHrv", "lastNightAvg", "weeklyAvg",
    "vo2MaxPreciseValue", "vo2MaxValue", "score", "hrvWeeklyAverage",
}

MAX_ARRAY = 3
rng = random.Random(20260802)  # deterministic, so fixtures are stable


def jitter(value: float | int) -> float | int:
    if value in (0, None):
        return value
    factor = rng.uniform(0.90, 1.10)
    result = float(value) * factor
    return round(result) if isinstance(value, int) else round(result, 2)


def scrub(node: Any, key: str | None = None) -> Any:
    if isinstance(node, dict):
        return {
            k: scrub(v, k) for k, v in node.items() if k not in DROP_KEYS
        }
    if isinstance(node, list):
        return [scrub(v, key) for v in node[:MAX_ARRAY]]
    if key in JITTER_KEYS and isinstance(node, (int, float)) and not isinstance(node, bool):
        return jitter(node)
    return node


def main() -> None:
    if not RAW.exists():
        raise SystemExit(f"No discovery data at {RAW}. Run discover_garmin.py first.")
    OUT.mkdir(parents=True, exist_ok=True)

    written = 0
    for src in sorted(RAW.glob("*.json")):
        data = json.loads(src.read_text(encoding="utf-8"))
        (OUT / src.name).write_text(
            json.dumps(scrub(data), indent=1), encoding="utf-8"
        )
        written += 1

    print(f"Scrubbed {written} fixtures -> {OUT.relative_to(REPO_ROOT)}")
    print("Review before committing. These are committed to a PUBLIC repository.")


if __name__ == "__main__":
    main()
