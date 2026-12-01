"""Run StudyCoach as a mailbox agent: `uv run python agent.py` (same as `uv run study-coach`)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from study_coach.agent import main  # noqa: E402

if __name__ == "__main__":
    main()
