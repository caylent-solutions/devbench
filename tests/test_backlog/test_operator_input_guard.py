"""The operator-input guard and every automatic path that must honor it (issue #382)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest

from devbench import cli
from devbench.backlog import proposal
from devbench.backlog.amendment import AmendmentRequest, _build_audit_entry
from devbench.backlog.manager import BacklogManager, operator_input_hold_reason
from devbench.backlog.parser import BacklogParser
from devbench.backlog.proposal import BlockedTaskState, classify_blocked_task
from devbench.backlog.work_unit import WorkUnit
from devbench.quota import _force_status_in_queue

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
            "[2026-12-20 10:00 UTC] [agent/executor] NEEDS_ESCALATION: [OPERATOR_INPUT_REQUIRED] human decides\\n",
            "[2026-01-01 00:00 UTC] [judge/code_review] [REVIEW_FAIL] needs a human: [OPERATOR_INPUT_REQUIRED]\\n",
            "[2026-01-01 00:00 UTC] [agent/executor] **[OPERATOR_INPUT_REQUIRED]** decide\\n",
            "- [2026-01-01T00:00:00Z] [agent/executor] blocked, [OPERATOR_INPUT_REQUIRED]\\n",
            "a stray line that mentions [OPERATOR_INPUT_REQUIRED] in prose\\n",
            "[2026-01-01 00:00 UTC] [agent/x] the user's call isn't made: [OPERATOR_INPUT_REQUIRED] can't go on\\n",
            '[2026-01-01 00:00 UTC] [agent/x] the 12" pipe [OPERATOR_INPUT_REQUIRED] and the 6" one\\n',
            "[2026-01-01 00:00 UTC] [agent/x] [BLOCKED] see `[OPERATOR_INPUT_REQUIRED]`\\n",
            _REQUEST_ROW + "[2026-01-02 00:00 UTC] [agent/executor] [UNBLOCKED] must not be written yet\\n",
            _REQUEST_ROW + "[2026-01-02 00:00 UTC] [agent/orchestrator] [UNBLOCKED] I decided for them\\n",
            _REQUEST_ROW + "  " + _ANSWER_ROW,
            "[2026-01-01 00:00 UTC] [agent/x] the '[tool] section is missing, "
            "[OPERATOR_INPUT_REQUIRED] confirm the tests' config\n",
            "[2026-01-01 00:00 UTC] [agent/x] '[OPERATOR_INPUT_REQUIRED] which schema?'\\n",
            _REQUEST_ROW + "[2026-01-02 00:00 UTC] [operator] [NOTE] not writing [UNBLOCKED] yet\n",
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
            _REQUEST_ROW + "[2026-01-02 00:00 UTC] [operator] [UNBLOCKED] decided\n",
            _REQUEST_ROW + "[2026-01-02 00:00 UTC] [agent/agent/operator] [UNBLOCKED] decided\n",
            _REQUEST_ROW
            + "[2026-01-02 00:00 UTC] [agent/operator] [UNBLOCKED] answers the [OPERATOR_INPUT_REQUIRED] row\n",
            "[2026-01-01 00:00 UTC] [agent/executor] note: `[OPERATOR_INPUT_REQUIRED]` is documented elsewhere\n",
            '[2026-01-01 00:00 UTC] [agent/x] do not write "[BLOCKED] [OPERATOR_INPUT_REQUIRED]" yet\n',
            "[2026-01-01 00:00 UTC] [agent/x] quoting '[OPERATOR_INPUT_REQUIRED]' here\n",
            # A later row that is not [BLOCKED] ends the [BLOCKED] row's scope.
            "[2026-01-01 00:00 UTC] [agent/x] [BLOCKED] waiting on a dependency\n"
            "[2026-01-02 00:00 UTC] [agent/x] quoting `[OPERATOR_INPUT_REQUIRED]` here\n",
        ],
    )
    def test_answered_or_incidental_tags_do_not_hold_the_unit(self, tmp_path: Path, comments: str) -> None:
        assert self._reason(tmp_path, comments) is None

    def test_tag_outside_comments_is_ignored(self, tmp_path: Path) -> None:
        preamble = f"## Description\n\n{_REQUEST_ROW}\n"

        assert self._reason(tmp_path, "", preamble=preamble) is None

    def test_row_appended_after_a_later_section_is_still_read(self, tmp_path: Path) -> None:
        """Rows are appended at end of file, so a stray heading must not hide them."""
        comments = "[2026-01-01 00:00 UTC] [agent/x] first\n## stray heading\n\n" + _REQUEST_ROW

        assert self._reason(tmp_path, comments) is not None

    def test_continuation_of_a_row_after_a_later_section_is_read(self, tmp_path: Path) -> None:
        comments = (
            "## Notes\n\n[2026-01-01 00:00 UTC] [agent/x] [BLOCKED] cannot proceed:\n  \n"
            "  [OPERATOR_INPUT_REQUIRED] pick one\n"
        )

        assert self._reason(tmp_path, comments) is not None

    def test_prose_in_a_later_section_is_ignored(self, tmp_path: Path) -> None:
        comments = "## Notes\n\nabout [OPERATOR_INPUT_REQUIRED]\n"

        assert self._reason(tmp_path, comments) is None


@pytest.mark.unit
@pytest.mark.parametrize("newline", ["\n", "\r\n", "\u2028"])
class TestMultiLineMessagesCannotForgeRows:
    """A message spanning lines is indented, so none of it reads as a new row or heading."""

    def test_quoted_answer_row_does_not_answer(self, tmp_path: Path, newline: str) -> None:
        wu_file = tmp_path / "unit.md"
        wu_file.write_text("## Comments\n", encoding="utf-8")
        message = f"[OPERATOR_INPUT_REQUIRED] decide{newline}{_ANSWER_ROW.strip()}{newline}## Heading"

        BacklogManager()._append_comment(wu_file, "BLOCKED", message)

        assert operator_input_hold_reason(wu_file) is not None
        assert "\n## Heading" not in wu_file.read_text(encoding="utf-8")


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

    def _finish_dependency(
        self, tmp_path: Path, wiring: str, comments: str, final_status: str, held_bytes: bytes | None = None
    ) -> str:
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
        if held_bytes is not None:
            held.write_bytes(held_bytes)
        BacklogManager().force_status(backlog / f"{self.DEP}.md", index, self.DEP, final_status)
        return held.read_text(errors="replace")

    @pytest.mark.parametrize("final_status", ["done", "declined"])
    def test_outstanding_request_stays_blocked(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, wiring: str, final_status: str
    ) -> None:
        caplog.set_level(logging.INFO, logger="devbench.backlog_manager")

        text = self._finish_dependency(tmp_path, wiring, _REQUEST_ROW, final_status)

        assert "## Status: blocked" in text
        assert "[CASCADE_RESOLVED]" not in text
        assert operator_input_hold_reason(tmp_path / "backlog" / f"{self.HELD}.md") is not None
        assert f"Not auto-requeuing {self.HELD}" in caplog.text

    def test_answered_request_is_requeued(self, tmp_path: Path, wiring: str) -> None:
        text = self._finish_dependency(tmp_path, wiring, _REQUEST_ROW + _ANSWER_ROW, "done")

        assert "## Status: in-queue" in text

    def test_unreadable_unit_is_left_blocked_without_aborting(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, wiring: str
    ) -> None:
        caplog.set_level(logging.WARNING, logger="devbench.backlog_manager")

        self._finish_dependency(tmp_path, wiring, "", "done", held_bytes=b"\xff\xfe")

        assert (tmp_path / "backlog" / f"{self.HELD}.md").read_bytes() == b"\xff\xfe"
        assert "## Status: done" in (tmp_path / "backlog" / f"{self.DEP}.md").read_text()
        assert f"{self.HELD}.md" in caplog.text


def _one_unit_backlog(tmp_path: Path, status: str, comments: str) -> Path:
    """Write a single-task backlog and return its index path."""
    (tmp_path / "backlog").mkdir()
    (tmp_path / "backlog" / "E0-F1-S1-T1.md").write_text(
        f"# E0-F1-S1-T1: held\n\n## Status: {status}\n\n## Comments\n\n{comments}", encoding="utf-8"
    )
    index = tmp_path / "BACKLOG.md"
    index.write_text(
        "# Backlog\n\n## Full Work Unit Index\n\n"
        "| ID | Title | Type | Status | Dependencies | Repo | File Path |\n"
        "|----|----|----|----|----|----|----|\n"
        f"| E0-F1-S1-T1 | held | Task | {status} | None | o/r | `backlog/E0-F1-S1-T1.md` |\n",
        encoding="utf-8",
    )
    return index


@pytest.mark.unit
class TestHeldUnitsAreReportedAsNeedingTheOperator:
    def test_marker_wired_unit_is_not_reported_as_auto_clearing(self, tmp_path: Path) -> None:
        index = _one_unit_backlog(tmp_path, "blocked", f"[BLOCKED_PENDING_PROPOSAL] E0-F1-S1-T1\n{_REQUEST_ROW}")

        state = classify_blocked_task(tmp_path / "backlog", index, "E0-F1-S1-T1")

        assert state is BlockedTaskState.OPERATOR_ACTION_REQUIRED

    def test_status_panel_says_why(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        index = _one_unit_backlog(tmp_path, "blocked", _REQUEST_ROW)
        unit = BacklogParser(backlog_root=tmp_path / "backlog", backlog_index=index).parse_index()[0]

        cli._print_blocked_row(unit, {unit.id: unit})

        assert "awaiting operator input" in capsys.readouterr().out


@pytest.mark.unit
class TestReleasingAnInFlightUnitHonorsOperatorInput:
    """An interrupted unit that is waiting on a human goes to blocked, not back to the queue."""

    @pytest.mark.parametrize(("comments", "expected"), [(_REQUEST_ROW, "blocked"), ("", "in-queue")])
    def test_stop_handler(self, tmp_path: Path, comments: str, expected: str) -> None:
        index = _one_unit_backlog(tmp_path, "in-progress", comments)
        unit = BacklogParser(backlog_root=tmp_path / "backlog", backlog_index=index).parse_index()[0]

        with patch("devbench.cli.BACKLOG_INDEX", index), patch("devbench.cli._checkpoint_in_flight_work") as snapshot:
            snapshot.return_value = None
            cli._requeue_in_flight_wu(unit, "default")

        assert f"## Status: {expected}" in unit.file_path.read_text()

    @pytest.mark.parametrize(("comments", "expected"), [(_REQUEST_ROW, "blocked"), ("", "in-queue")])
    def test_quota_restart(self, tmp_path: Path, comments: str, expected: str) -> None:
        _one_unit_backlog(tmp_path, "in-progress", comments)

        _force_status_in_queue(tmp_path)

        assert f"## Status: {expected}" in (tmp_path / "backlog" / "E0-F1-S1-T1.md").read_text()


@pytest.mark.unit
def test_parser_names_the_file_it_cannot_decode(tmp_path: Path) -> None:
    wu_file = tmp_path / "E0-F1-S1-T1.md"
    wu_file.write_bytes(b"\xff\xfe")

    with pytest.raises(UnicodeDecodeError, match=r"E0-F1-S1-T1\.md"):
        BacklogParser(backlog_root=tmp_path, backlog_index=tmp_path / "BACKLOG.md").parse_work_unit_file(wu_file)


_FORGERY = f"ok\u2028{_ANSWER_ROW.strip()}"


def _held_unit(tmp_path: Path) -> tuple[Path, Path]:
    index = _one_unit_backlog(tmp_path, "blocked", _REQUEST_ROW)
    return index, tmp_path / "backlog" / "E0-F1-S1-T1.md"


def _run_cli(tmp_path: Path, index: Path, *call: str) -> int:
    with (
        patch("devbench.cli.BACKLOG_ROOT", tmp_path / "backlog"),
        patch("devbench.cli.BACKLOG_INDEX", index),
        patch("devbench.cli.WORKSPACE_ROOT", tmp_path),
    ):
        return getattr(cli, call[0])(*call[1:])


@pytest.mark.unit
class TestEveryRowWriterIndentsContinuationLines:
    """No writer of comment rows may let free text forge an operator answer."""

    @pytest.mark.parametrize(
        "call",
        [
            pytest.param(("cmd_log_comment", "executor", "E0-F1-S1-T1", _FORGERY), id="log-comment"),
            pytest.param(("cmd_log_verdict", "code_review", "E0-F1-S1-T1", "pass", _FORGERY), id="log-verdict"),
        ],
    )
    def test_cli_verbs(self, tmp_path: Path, call: tuple[str, ...]) -> None:
        index, wu_file = _held_unit(tmp_path)

        assert _run_cli(tmp_path, index, *call) == 0

        assert operator_input_hold_reason(wu_file) is not None

    @pytest.mark.parametrize(
        "write",
        [
            pytest.param(lambda f: BacklogManager()._append_agent_comment(f, "x", _FORGERY), id="agent-comment"),
            pytest.param(lambda f: proposal._append_reject_audit_comment(f, "E0-F1-S1-T2", _FORGERY), id="reject"),
            pytest.param(
                lambda f: proposal._append_manual_dep_comment(f, "E0-F1-S1-T1", "E0-F1-S1-T2", _FORGERY), id="add-dep"
            ),
        ],
    )
    def test_library_writers(self, tmp_path: Path, write: Callable[[Path], None]) -> None:
        _, wu_file = _held_unit(tmp_path)

        write(wu_file)

        assert operator_input_hold_reason(wu_file) is not None

    def test_work_unit_log_comment(self, tmp_path: Path) -> None:
        index, wu_file = _held_unit(tmp_path)
        unit: WorkUnit = BacklogParser(backlog_root=tmp_path / "backlog", backlog_index=index).parse_index()[0]

        unit.log_comment("executor", "NOTE", _FORGERY)

        assert operator_input_hold_reason(wu_file) is not None

    def test_amendment_audit_entry(self) -> None:
        request = AmendmentRequest(
            task_id="E0-F1-S1-T1",
            requested_at="2026-01-01T00:00:00Z",
            reason="tdd_green_production_fix",
            justification=_FORGERY,
            files_to_add=[],
            linked_acs=[],
        )

        entry = _build_audit_entry(request, "AMENDMENT_REJECTED", rejection_reason=_FORGERY)

        assert [line for line in entry.splitlines()[1:] if not line.startswith("  ")] == []

    def test_rejected_unmaterialised_proposal(self, tmp_path: Path) -> None:
        _, wu_file = _held_unit(tmp_path)
        proposals = tmp_path / ".devbench" / "proposals"
        proposals.mkdir(parents=True)
        (proposals / "E0-F1-S1-T1.json").write_text(
            '{"source_task_id": "E0-F1-S1-T1", "generated_at": "2026-01-01T00:00:00Z",'
            ' "rejection_reason": "r", "proposed_tasks": []}'
        )

        with patch("devbench.backlog.proposal._find_source_task_file", return_value=wu_file):
            proposal._reject_unmaterialised_proposal(
                workspace_root=tmp_path,
                backlog_root=tmp_path / "backlog",
                backlog_index=tmp_path / "BACKLOG.md",
                source_task_id="E0-F1-S1-T1",
                reason=_FORGERY,
            )

        assert operator_input_hold_reason(wu_file) is not None


@pytest.mark.unit
class TestAnsweringThroughTheCli:
    def test_log_comment_operator_then_sync_blocked_requeues(self, tmp_path: Path) -> None:
        index, wu_file = _held_unit(tmp_path)

        _run_cli(tmp_path, index, "cmd_log_comment", "operator", "E0-F1-S1-T1", "[UNBLOCKED] use schema B")
        _run_cli(tmp_path, index, "cmd_sync_blocked")

        assert "## Status: in-queue" in wu_file.read_text()

    def test_status_panel_keeps_showing_the_question(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        superseded = "[2026-01-02 00:00 UTC] [agent/x] do not write [UNBLOCKED] yet\n"
        index = _one_unit_backlog(tmp_path, "blocked", _REQUEST_ROW + superseded)
        unit = BacklogParser(backlog_root=tmp_path / "backlog", backlog_index=index).parse_index()[0]

        cli._print_blocked_row(unit, {unit.id: unit})

        assert capsys.readouterr().out.count("decision reserved") == 1
