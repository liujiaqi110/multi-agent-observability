"""Database schema (SQLAlchemy Core). Works on SQLite and PostgreSQL.

Timestamps are stored twice: an ISO-8601 UTC string (``*_at``) for humans and an
integer epoch-nanosecond column (``*_ns``) for ordering. Durations measured with a
monotonic clock are stored separately (``duration_ms``) from wall-clock values.
"""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import Table as _Table

metadata = MetaData()

traces = _Table(
    "traces",
    metadata,
    Column("trace_id", String(32), primary_key=True),
    Column("task_id", String(128), nullable=False),
    Column("session_id", String(128), nullable=False),
    Column("run_id", String(64), nullable=False),
    Column("scenario_id", String(128), nullable=False),
    Column("workflow", String(32)),  # application type (travel/rag/code/data/approval)
    Column("status", String(32), nullable=False),  # running | completed | failed | cancelled
    Column("outcome", String(64)),  # plan | clarification | no_feasible_plan | budget_conflict | error ...
    Column("started_at", String(40), nullable=False),
    Column("ended_at", String(40)),
    Column("start_ns", BigInteger, nullable=False),
    Column("end_ns", BigInteger),
    Column("duration_ms", Float),  # monotonic
    Column("config_version", String(64), nullable=False),
    Column("provider", String(64)),
    Column("model", String(128)),
    Column("seed", Integer),
    Column("experiment_id", String(64)),
    Column("replay_of", String(32)),
    Column("replay_mode", String(32)),
    Column("input", JSON),
    Column("output", JSON),
    Column("error", Text),
    Column("attributes", JSON),
)
Index("ix_traces_start", traces.c.start_ns)
Index("ix_traces_experiment", traces.c.experiment_id)

spans = _Table(
    "spans",
    metadata,
    Column("span_id", String(16), primary_key=True),
    Column("trace_id", String(32), ForeignKey("traces.trace_id", ondelete="CASCADE"), nullable=False),
    Column("parent_span_id", String(16)),
    Column("name", String(256), nullable=False),
    Column("agent_id", String(64)),
    Column("operation", String(128)),
    Column("span_kind", String(32)),  # agent | tool | llm | message.send | message.receive | internal
    Column("call_key", String(256)),
    Column("started_at", String(40), nullable=False),
    Column("ended_at", String(40)),
    Column("start_ns", BigInteger, nullable=False),
    Column("end_ns", BigInteger),
    Column("duration_ms", Float),  # monotonic
    Column("status", String(16), nullable=False),  # ok | error | unset
    Column("error_type", String(128)),
    Column("error_message", Text),
    Column("model", String(128)),
    Column("input_tokens", Integer),  # null when unknown -- never fabricated as 0
    Column("output_tokens", Integer),
    Column("cost", Float),
    Column("input", JSON),
    Column("output", JSON),
    Column("depends_on", JSON),  # explicit data-dependency span ids
    Column("links", JSON),  # OTel span links [{trace_id, span_id, attributes}]
    Column("attributes", JSON),
)
Index("ix_spans_trace", spans.c.trace_id, spans.c.start_ns)

events = _Table(
    "events",
    metadata,
    Column("event_id", String(36), primary_key=True),
    Column("trace_id", String(32), ForeignKey("traces.trace_id", ondelete="CASCADE"), nullable=False),
    Column("span_id", String(16), nullable=False),
    Column("event_type", String(64), nullable=False),
    Column("timestamp", String(40), nullable=False),
    Column("ts_ns", BigInteger, nullable=False),
    Column("sequence", Integer, nullable=False),
    Column("attributes", JSON),
    UniqueConstraint("trace_id", "sequence", name="uq_event_sequence"),
)
Index("ix_events_trace", events.c.trace_id, events.c.sequence)

messages = _Table(
    "messages",
    metadata,
    Column("message_id", String(36), primary_key=True),
    Column("trace_id", String(32), ForeignKey("traces.trace_id", ondelete="CASCADE"), nullable=False),
    Column("sender_agent_id", String(64), nullable=False),
    Column("receiver_agent_id", String(64), nullable=False),
    Column("send_span_id", String(16), nullable=False),
    Column("receive_span_id", String(16)),
    Column("correlation_id", String(64), nullable=False),
    Column("message_type", String(64)),
    Column("sent_at", String(40)),
    Column("received_at", String(40)),
    Column("payload", JSON),
)
Index("ix_messages_trace", messages.c.trace_id)

checkpoints = _Table(
    "checkpoints",
    metadata,
    Column("checkpoint_id", String(36), primary_key=True),
    Column("trace_id", String(32), ForeignKey("traces.trace_id", ondelete="CASCADE"), nullable=False),
    Column("span_id", String(16)),
    Column("stage", String(64), nullable=False),
    Column("iteration", Integer, nullable=False),
    Column("sequence", Integer, nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("state", JSON),
)

evaluations = _Table(
    "evaluations",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("trace_id", String(32), ForeignKey("traces.trace_id", ondelete="CASCADE"), nullable=False),
    Column("evaluation_run_id", String(36), nullable=False),
    Column("category", String(16), nullable=False),  # outcome | trajectory
    Column("metric", String(64), nullable=False),
    Column("evaluator", String(64), nullable=False),
    Column("evaluator_version", String(32), nullable=False),
    Column("applicable", Boolean, nullable=False),
    Column("score", Float),  # null when not applicable / unparseable
    Column("passed", Boolean),  # null when inconclusive
    Column("verdict", String(16)),  # pass | fail | inconclusive | not_applicable
    Column("evidence", JSON),
    Column("judge", JSON),  # model, prompt, rubric, temperature, raw_output, parse_status
    Column("evaluation_status", String(16), nullable=False),  # provisional | approved
    Column("human_approved", Boolean, nullable=False),
    Column("created_at", String(40), nullable=False),
)
Index("ix_eval_trace", evaluations.c.trace_id)

annotations = _Table(
    "annotations",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("trace_id", String(32), ForeignKey("traces.trace_id", ondelete="CASCADE"), nullable=False),
    Column("metric", String(64), nullable=False),
    Column("label", String(16), nullable=False),  # pass | fail
    Column("annotator", String(64), nullable=False),
    Column("note", Text),
    Column("created_at", String(40), nullable=False),
)

attributions = _Table(
    "attributions",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("trace_id", String(32), ForeignKey("traces.trace_id", ondelete="CASCADE"), nullable=False),
    Column("method", String(64), nullable=False),
    Column("method_version", String(32), nullable=False),
    Column("verdict", String(16), nullable=False),  # fault | no_fault | unknown
    Column("candidates", JSON),
    Column("details", JSON),
    Column("created_at", String(40), nullable=False),
)

replays = _Table(
    "replays",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("source_trace_id", String(32), nullable=False),
    Column("mode", String(32), nullable=False),  # event | recorded | reexecute
    Column("new_trace_id", String(32)),
    Column("from_checkpoint", String(64)),
    Column("result", JSON),
    Column("created_at", String(40), nullable=False),
)

jobs = _Table(
    "jobs",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("kind", String(32), nullable=False),
    Column("params", JSON),
    Column("status", String(16), nullable=False),  # queued | running | done | failed | interrupted
    Column("attempts", Integer, nullable=False),
    Column("result", JSON),
    Column("error", Text),
    Column("created_at", String(40), nullable=False),
    Column("updated_at", String(40), nullable=False),
)

side_effects = _Table(
    "side_effects",
    metadata,
    Column("idempotency_key", String(256), primary_key=True),
    Column("trace_id", String(32), nullable=False),
    Column("tool", String(64), nullable=False),
    Column("request", JSON),
    Column("result", JSON),
    Column("created_at", String(40), nullable=False),
)

benchmark_runs = _Table(
    "benchmark_runs",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("name", String(128), nullable=False),
    Column("split", String(32), nullable=False),
    Column("dataset_version", String(64), nullable=False),
    Column("git_sha", String(64)),
    Column("config", JSON),
    Column("summary", JSON),
    Column("samples", JSON),
    Column("created_at", String(40), nullable=False),
)

# --------------------------------------------------------------------------------------
# Ground truth lives in a separate MetaData / database. Only fault_injection and the
# benchmark scorer may touch it (enforced by tests/unit/test_isolation.py).
# --------------------------------------------------------------------------------------
gt_metadata = MetaData()

ground_truth = _Table(
    "ground_truth",
    gt_metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("trace_id", String(32), nullable=False),
    Column("fault_id", String(64), nullable=False),
    Column("fault_type", String(64), nullable=False),
    Column("target_agent", String(64)),
    Column("target_operation", String(128)),
    Column("injected_span_ids", JSON),  # every span where this fault was applied
    Column("root_span_id", String(16)),  # first injected span
    Column("params", JSON),
    Column("seed", Integer),
    Column("created_at", String(40), nullable=False),
)
Index("ix_gt_trace", ground_truth.c.trace_id)

# --------------------------------------------------------------------------------------
# v1.2 blind annotation: items are opaque handles on traces; labels never reference ground truth.
# --------------------------------------------------------------------------------------
annotation_items = _Table(
    "annotation_items",
    metadata,
    Column("item_id", String(40), primary_key=True),  # opaque, not derived from the trace id
    Column("trace_id", String(32), ForeignKey("traces.trace_id", ondelete="CASCADE"), nullable=False),
    Column("batch_id", String(64), nullable=False),
    Column("reference_path", String(512)),  # FactProvider snapshot shown to annotators (optional)
    Column("created_at", String(40), nullable=False),
)
Index("ix_annotation_items_batch", annotation_items.c.batch_id)

blind_labels = _Table(
    "blind_labels",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("item_id", String(40), ForeignKey("annotation_items.item_id", ondelete="CASCADE"), nullable=False),
    Column("annotator", String(64), nullable=False),
    Column("status", String(24), nullable=False),  # single_root|multi_root|non_fatal|environment|no_fault|insufficient
    Column("root_span_ids", JSON),
    Column("non_fatal_span_ids", JSON),
    Column("confidence", Integer, nullable=False),  # 1..5
    Column("evidence_span_ids", JSON),
    Column("rationale", Text),
    Column("created_at", String(40), nullable=False),
    UniqueConstraint("item_id", "annotator", name="uq_blind_label_item_annotator"),
)
