"""The operator-input guard and every automatic path that must honor it (issue #382)."""

from __future__ import annotations

from pathlib import Path

import pytest

from devbench.backlog.manager import BacklogManager, operator_input_hold_reason

_REQUEST_ROW = "[2026-01-01 00:00 UTC] [agent/orchestrator] [BLOCKED] [OPERATOR_INPUT_REQUIRED] decision reserved\n"
_ANSWER_ROW = "[2026-01-02 00:00 UTC] [agent/operator] [UNBLOCKED] decision recorded\n"


@pytest.mark.unit
class TestOperatorInputHoldReason:
    """Issue #382: the guard fails closed and reads audit rows, not substrings."""

    @staticmethod
    def _reason(tmp_path: Path, comments: str, preamble: str = "") -> str | None:
        wu_file = tmp_path / "unit.md"
        wu_file.write_text(f"{preamble}## Comments\n\n{comments}", encoding="utf-8")
        return operator_input_hold_reason(wu_file)

    def test_missing_file_holds_the_unit(self, tmp_path: Path) -> None:
        reason = operator_input_hold_reason(tmp_path / "missing.md")

        assert reason is not None
        assert "could not be verified" in reason
        assert "FileNotFoundError" in reason

    def test_invalid_utf8_holds_the_unit(self, tmp_path: Path) -> None:
        wu_file = tmp_path / "unit.md"
        wu_file.write_bytes(b"## Comments\n\n\xff\xfe")

        reason = operator_input_hold_reason(wu_file)

        assert reason is not None
        assert "could not be verified" in reason
        assert "UnicodeDecodeError" in reason

    @pytest.mark.parametrize(
        "comments",
        [
            _REQUEST_ROW,
            "[2026-01-01 00:00 EST] [backlog_manager] [BLOCKED] [OPERATOR_INPUT_REQUIRED] decide\n",
            "[2026-01-01 00:00 UTC] [agent/executor] [OPERATOR_INPUT_REQUIRED] decide\n",
            "[2026-01-01 00:00 UTC] [agent/executor] [BLOCKED] cannot go on: [OPERATOR_INPUT_REQUIRED]\n",
            "[2026-01-01 00:00 UTC] [backlog_manager] [BLOCKED] amendment rejected:\n"
            "needs [OPERATOR_INPUT_REQUIRED] sign-off\n",
            "[BLOCKED] [OPERATOR_INPUT_REQUIRED] hand-written row\n",
            _ANSWER_ROW + _REQUEST_ROW,
            _REQUEST_ROW + "[2026-01-02 00:00 UTC] [agent/backlog_manager] [CASCADE_RECONCILED] re-queuing\n",
            _REQUEST_ROW
            + "[2026-01-02 00:00 UTC] [agent/executor] do not write [UNBLOCKED] until the operator answers\n",
            "[2026-01-01 00:00 UTC] [agent/orchestrator] [BLOCKED] [OPERATOR_INPUT_REQUIRED] "
            "do not write [UNBLOCKED] yet\n",
            _REQUEST_ROW + "[UNBLOCKED] no timestamp or author\n",
            _REQUEST_ROW + "> " + _ANSWER_ROW,
            _REQUEST_ROW + "[2026-01-02 00:00 UTC] [backlog_manager] [UNBLOCKED] deps satisfied\n",
            _REQUEST_ROW
            + "[2026-01-02 00:00 UTC] [agent/backlog_manager] [UNBLOCKED] [CASCADE_RESOLVED] dependency done\n",
        ],
    )
    def test_outstanding_request_holds_the_unit(self, tmp_path: Path, comments: str) -> None:
        reason = self._reason(tmp_path, comments)

        assert reason is not None
        assert "operator action required" in reason

    @pytest.mark.parametrize(
        "comments",
        [
            "",
            _REQUEST_ROW + _ANSWER_ROW,
            "[2026-01-01 00:00 UTC] [agent/executor] note: [OPERATOR_INPUT_REQUIRED] is documented elsewhere\n",
            "[2026-01-01 00:00 UTC] [judge/code_review] [REVIEW_FAIL] quotes [OPERATOR_INPUT_REQUIRED]\n",
            "a stray line that mentions [OPERATOR_INPUT_REQUIRED] in prose\n",
            _REQUEST_ROW + _ANSWER_ROW + "[2026-01-03 00:00 UTC] [agent/x] mentions [OPERATOR_INPUT_REQUIRED]\n",
        ],
    )
    def test_answered_or_incidental_tags_do_not_hold_the_unit(self, tmp_path: Path, comments: str) -> None:
        assert self._reason(tmp_path, comments) is None

    def test_tag_outside_comments_is_ignored(self, tmp_path: Path) -> None:
        preamble = f"## Description\n\n{_REQUEST_ROW}\n"

        assert self._reason(tmp_path, "", preamble=preamble) is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "wiring",
    [
        pytest.param("dependency-table", id="regular-dep-cascade"),
        pytest.param("proposal-marker", id="marker-cascade"),
    ],
)
class TestAutoRequeueHonorsOperatorInput:
    """A dependency finishing must not re-queue a unit that is waiting on a human."""

    DEP = "E0-F1-S1-T1"
    HELD = "E0-F1-S1-T2"

    def _finish_dependency(self, tmp_path: Path, wiring: str, comments: str, final_status: str) -> str:
        """Block ``HELD`` on ``DEP``, finish ``DEP``, and return ``HELD``'s file text."""
        backlog = tmp_path / "backlog"
        backlog.mkdir()
        dependencies = ""
        if wiring == "dependency-table":
            dependencies = (
                f"## Dependencies\n\n| ID | Title | Status |\n|----|----|----|\n| {self.DEP} | dep | in-progress |\n\n"
            )
        else:
            comments = f"[BLOCKED_PENDING_PROPOSAL] {self.DEP}\n{comments}"
        (backlog / f"{self.DEP}.md").write_text(f"# {self.DEP}: dep\n\n## Status: in-progress\n")
        held = backlog / f"{self.HELD}.md"
        held.write_text(f"# {self.HELD}: held\n\n## Status: blocked\n\n{dependencies}## Comments\n\n{comments}")
        index = tmp_path / "BACKLOG.md"
        index.write_text(
            "# Backlog\n\n## Full Work Unit Index\n\n"
            "| ID | Title | Type | Status | Dependencies | Repo | File Path |\n"
            "|----|----|----|----|----|----|----|\n"
            f"| {self.DEP} | dep | Task | in-progress | None | o/r | `backlog/{self.DEP}.md` |\n"
            f"| {self.HELD} | held | Task | blocked | {self.DEP} | o/r | `backlog/{self.HELD}.md` |\n"
        )
        BacklogManager().force_status(backlog / f"{self.DEP}.md", index, self.DEP, final_status)
        return held.read_text()

    @pytest.mark.parametrize("final_status", ["done", "declined"])
    def test_outstanding_request_stays_blocked(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, wiring: str, final_status: str
    ) -> None:
        text = self._finish_dependency(tmp_path, wiring, _REQUEST_ROW, final_status)

        assert "## Status: blocked" in text
        assert "[CASCADE_RESOLVED]" not in text
        assert operator_input_hold_reason(tmp_path / "backlog" / f"{self.HELD}.md") is not None
        assert f"Not auto-requeuing {self.HELD}" in caplog.text

    def test_answered_request_is_requeued(self, tmp_path: Path, wiring: str) -> None:
        text = self._finish_dependency(tmp_path, wiring, _REQUEST_ROW + _ANSWER_ROW, "done")

        assert "## Status: in-queue" in text
