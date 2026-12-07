"""Detects repeated tool calls, edit-revert flip-flops, and stagnant error loops."""
import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple


def normalize_error_signature(error_text: str) -> str:
    """Normalize stack trace / error output to a stable canonical hash."""
    if not error_text or not error_text.strip():
        return ""
    cleaned = error_text.strip()
    cleaned = re.sub(r"0x[0-9a-fA-F]+", "<HEX>", cleaned)
    cleaned = re.sub(r"\bline\s+\d+\b", "line <N>", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r":[0-9]+(?::[0-9]+)?", ":<N>", cleaned)
    cleaned = re.sub(r"\b\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\b", "<TS>", cleaned)
    cleaned = re.sub(r"/(?:tmp|var/folders)/[^\s'\"]+", "<TMP>", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]


def _canonical_args(args: Any) -> str:
    try:
        return json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    except TypeError:
        return repr(args)


@dataclass
class AgentStepRecord:
    """Structured single step from an agent harness log."""

    step: int
    tool: str
    args: Dict[str, Any] = field(default_factory=dict)
    file_path: str = ""
    content_hash: str = ""
    content: str = ""
    error: str = ""
    status: str = "ok"
    tokens: int = 0

    @classmethod
    def from_dict(cls, data: Dict[str, Any], idx: int = 1) -> "AgentStepRecord":
        raw_content = str(data.get("content", ""))
        chash = str(data.get("content_hash", ""))
        if not chash and raw_content:
            chash = hashlib.sha256(raw_content.encode("utf-8")).hexdigest()[:16]
        err = str(data.get("error", ""))
        status = str(data.get("status", "error" if err else "ok")).lower()
        return cls(
            step=int(data.get("step", data.get("step_index", idx))),
            tool=str(data.get("tool", data.get("action_type", "unknown"))).lower(),
            args=dict(data.get("args", {})),
            file_path=str(data.get("file_path", data.get("args", {}).get("file_path", ""))).replace("\\", "/"),
            content_hash=chash,
            content=raw_content,
            error=err,
            status=status,
            tokens=int(data.get("tokens", 0)),
        )


@dataclass
class ThrashEvent:
    """Detected thrash pattern spanning a step range."""

    kind: str  # identical_tool_loop, edit_revert_flip_flop, stagnant_error_loop, zero_progress_burn
    start_step: int
    end_step: int
    severity: str  # high, medium
    occurrences: int
    wasted_tokens: int
    summary: str
    signature: str = ""


@dataclass
class ThrashReport:
    """Aggregate loop thrash diagnostics and intervention guidance."""

    thrashing: bool
    health_status: str  # healthy, warning, thrashing
    thrash_score: float
    total_steps: int
    wasted_steps: int
    wasted_tokens: int
    recommended_action: str
    events: List[ThrashEvent] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "thrashing": self.thrashing,
            "health_status": self.health_status,
            "thrash_score": self.thrash_score,
            "total_steps": self.total_steps,
            "wasted_steps": self.wasted_steps,
            "wasted_tokens": self.wasted_tokens,
            "recommended_action": self.recommended_action,
            "events": [
                {
                    "kind": e.kind,
                    "start_step": e.start_step,
                    "end_step": e.end_step,
                    "severity": e.severity,
                    "occurrences": e.occurrences,
                    "wasted_tokens": e.wasted_tokens,
                    "summary": e.summary,
                    "signature": e.signature,
                }
                for e in self.events
            ],
        }


class AgentLoopThrashDetector:
    """Analyzes coding-agent step logs for thrashing and degenerate loops."""

    def __init__(
        self,
        repeat_threshold: int = 3,
        error_repeat_threshold: int = 3,
        flip_flop_threshold: int = 1,
        burn_window_steps: int = 5,
    ) -> None:
        self.repeat_threshold = max(2, repeat_threshold)
        self.error_repeat_threshold = max(2, error_repeat_threshold)
        self.flip_flop_threshold = max(1, flip_flop_threshold)
        self.burn_window_steps = max(3, burn_window_steps)

    def _detect_identical_tool_streaks(
        self, steps: Sequence[AgentStepRecord]
    ) -> Tuple[List[ThrashEvent], set]:
        events: List[ThrashEvent] = []
        wasted_indices: set = set()
        if not steps:
            return events, wasted_indices

        streak_start = 0
        prev_sig: Optional[Tuple[str, str, str]] = None
        for idx, st in enumerate(steps):
            sig = (st.tool, _canonical_args(st.args), st.file_path)
            if sig == prev_sig:
                continue
            streak_len = idx - streak_start
            if streak_len >= self.repeat_threshold:
                toks = sum(s.tokens for s in steps[streak_start + 1 : idx])
                for w_i in range(streak_start + 1, idx):
                    wasted_indices.add(w_i)
                events.append(
                    ThrashEvent(
                        kind="identical_tool_loop",
                        start_step=steps[streak_start].step,
                        end_step=steps[idx - 1].step,
                        severity="high",
                        occurrences=streak_len,
                        wasted_tokens=toks,
                        summary=f"Tool '{steps[streak_start].tool}' repeated identically {streak_len} times",
                        signature=f"{steps[streak_start].tool}:{hashlib.md5(prev_sig[1].encode()).hexdigest()[:8]}",
                    )
                )
            streak_start = idx
            prev_sig = sig

        streak_len = len(steps) - streak_start
        if streak_len >= self.repeat_threshold and prev_sig is not None:
            toks = sum(s.tokens for s in steps[streak_start + 1 :])
            for w_i in range(streak_start + 1, len(steps)):
                wasted_indices.add(w_i)
            events.append(
                ThrashEvent(
                    kind="identical_tool_loop",
                    start_step=steps[streak_start].step,
                    end_step=steps[-1].step,
                    severity="high",
                    occurrences=streak_len,
                    wasted_tokens=toks,
                    summary=f"Tool '{steps[streak_start].tool}' repeated identically {streak_len} times",
                    signature=f"{steps[streak_start].tool}:{hashlib.md5(prev_sig[1].encode()).hexdigest()[:8]}",
                )
            )
        return events, wasted_indices

    def _detect_edit_flip_flops(
        self, steps: Sequence[AgentStepRecord]
    ) -> Tuple[List[ThrashEvent], set]:
        events: List[ThrashEvent] = []
        wasted_indices: set = set()
        # Track state history per file_path: list of (step_idx, step_num, content_hash)
        file_history: Dict[str, List[Tuple[int, int, str]]] = defaultdict(list)

        for idx, st in enumerate(steps):
            if not st.file_path or not st.content_hash:
                continue
            hist = file_history[st.file_path]
            if not hist or hist[-1][2] != st.content_hash:
                hist.append((idx, st.step, st.content_hash))

        for fpath, hist in file_history.items():
            seen_pos: Dict[str, int] = {}
            reverts: List[Tuple[int, int, int, str]] = []
            for pos, (idx, step_num, chash) in enumerate(hist):
                if chash in seen_pos:
                    prev_pos = seen_pos[chash]
                    if pos - prev_pos >= 2:
                        reverts.append((hist[prev_pos][0], idx, step_num, chash))
                        for p in range(prev_pos + 1, pos + 1):
                            wasted_indices.add(hist[p][0])
                seen_pos[chash] = pos

            if len(reverts) >= self.flip_flop_threshold:
                first_idx = reverts[0][0]
                last_idx = reverts[-1][1]
                toks = sum(steps[i].tokens for i in range(first_idx + 1, last_idx + 1))
                events.append(
                    ThrashEvent(
                        kind="edit_revert_flip_flop",
                        start_step=steps[first_idx].step,
                        end_step=steps[last_idx].step,
                        severity="high",
                        occurrences=len(reverts),
                        wasted_tokens=toks,
                        summary=f"File '{fpath}' oscillated back to prior state {len(reverts)} time(s)",
                        signature=f"{fpath}:{reverts[-1][3]}",
                    )
                )
        return events, wasted_indices

    def _detect_stagnant_error_loops(
        self, steps: Sequence[AgentStepRecord]
    ) -> Tuple[List[ThrashEvent], set]:
        events: List[ThrashEvent] = []
        wasted_indices: set = set()
        err_occurrences: Dict[str, List[int]] = defaultdict(list)

        for idx, st in enumerate(steps):
            sig = normalize_error_signature(st.error)
            if sig:
                err_occurrences[sig].append(idx)

        for sig, idxs in err_occurrences.items():
            if len(idxs) >= self.error_repeat_threshold:
                for i in idxs[1:]:
                    wasted_indices.add(i)
                toks = sum(steps[i].tokens for i in idxs[1:])
                events.append(
                    ThrashEvent(
                        kind="stagnant_error_loop",
                        start_step=steps[idxs[0]].step,
                        end_step=steps[idxs[-1]].step,
                        severity="high",
                        occurrences=len(idxs),
                        wasted_tokens=toks,
                        summary=f"Identical normalized error signature occurred {len(idxs)} times without resolution",
                        signature=sig,
                    )
                )
        return events, wasted_indices

    def _detect_zero_progress_burn(
        self, steps: Sequence[AgentStepRecord]
    ) -> Tuple[List[ThrashEvent], set]:
        events: List[ThrashEvent] = []
        wasted_indices: set = set()
        fail_streak: List[int] = []
        for idx, st in enumerate(steps):
            if st.status in {"error", "fail", "failed"} or bool(st.error.strip()):
                fail_streak.append(idx)
            else:
                if len(fail_streak) >= self.burn_window_steps:
                    toks = sum(steps[i].tokens for i in fail_streak)
                    wasted_indices.update(fail_streak[1:])
                    events.append(
                        ThrashEvent(
                            kind="zero_progress_burn",
                            start_step=steps[fail_streak[0]].step,
                            end_step=steps[fail_streak[-1]].step,
                            severity="medium",
                            occurrences=len(fail_streak),
                            wasted_tokens=toks,
                            summary=f"Consecutive failing step streak of length {len(fail_streak)}",
                            signature="consecutive_failures",
                        )
                    )
                fail_streak = []
        if len(fail_streak) >= self.burn_window_steps:
            toks = sum(steps[i].tokens for i in fail_streak)
            wasted_indices.update(fail_streak[1:])
            events.append(
                ThrashEvent(
                    kind="zero_progress_burn",
                    start_step=steps[fail_streak[0]].step,
                    end_step=steps[fail_streak[-1]].step,
                    severity="medium",
                    occurrences=len(fail_streak),
                    wasted_tokens=toks,
                    summary=f"Consecutive failing step streak of length {len(fail_streak)}",
                    signature="consecutive_failures",
                )
            )
        return events, wasted_indices

    def analyze(self, steps: Sequence[Any]) -> ThrashReport:
        """Analyze structured agent step records for loop thrashing."""
        parsed: List[AgentStepRecord] = []
        for idx, item in enumerate(steps, start=1):
            if isinstance(item, AgentStepRecord):
                parsed.append(item)
            elif isinstance(item, dict):
                parsed.append(AgentStepRecord.from_dict(item, idx=idx))
            else:
                raise TypeError(f"Unsupported step record type: {type(item).__name__}")

        if not parsed:
            return ThrashReport(False, "healthy", 0.0, 0, 0, 0, "continue")

        e1, w1 = self._detect_identical_tool_streaks(parsed)
        e2, w2 = self._detect_edit_flip_flops(parsed)
        e3, w3 = self._detect_stagnant_error_loops(parsed)
        e4, w4 = self._detect_zero_progress_burn(parsed)

        events = e1 + e2 + e3 + e4
        wasted_idx = w1 | w2 | w3 | w4
        wasted_steps = len(wasted_idx)
        wasted_tokens = sum(parsed[i].tokens for i in wasted_idx)

        high_count = sum(1 for e in events if e.severity == "high")
        med_count = sum(1 for e in events if e.severity == "medium")
        waste_ratio = wasted_steps / max(1, len(parsed))
        raw_score = high_count * 35.0 + med_count * 18.0 + waste_ratio * 40.0
        thrash_score = round(min(100.0, raw_score), 2)

        if high_count > 0 or thrash_score >= 50.0:
            health = "thrashing"
            thrashing = True
            action = "halt_and_escalate" if high_count >= 2 else "inject_context_reset"
        elif med_count > 0 or thrash_score >= 20.0:
            health = "warning"
            thrashing = False
            action = "switch_strategy"
        else:
            health = "healthy"
            thrashing = False
            action = "continue"

        return ThrashReport(
            thrashing=thrashing,
            health_status=health,
            thrash_score=thrash_score,
            total_steps=len(parsed),
            wasted_steps=wasted_steps,
            wasted_tokens=wasted_tokens,
            recommended_action=action,
            events=events,
        )

    def analyze_jsonl(self, text: str) -> ThrashReport:
        rows = [json.loads(ln) for ln in text.splitlines() if ln.strip()]
        return self.analyze(rows)
