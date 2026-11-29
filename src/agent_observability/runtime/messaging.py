"""Agent-to-agent message envelopes with W3C trace-context propagation."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Protocol

from opentelemetry import trace as otel_trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from ..storage.store import Store
from ..telemetry.core import SpanHandle, Telemetry
from ..tools.executor import Recording
from ..utils import new_id, safe_payload, to_jsonable, utc_now_iso

_PROP = TraceContextTextMapPropagator()


@dataclass
class Envelope:
    message_id: str
    sender: str
    receiver: str
    message_type: str
    correlation_id: str
    carrier: dict[str, str]
    payload: Any
    send_span_id: str


@dataclass
class SendContext:
    trace_id: str
    sender: str
    receiver: str
    message_type: str
    call_key: str
    payload: Any
    span_id: str = ""


class MessageInterceptor(Protocol):
    def before_send(self, ctx: SendContext) -> Any: ...


class Messenger:
    def __init__(self, tel: Telemetry, store: Store, *, interceptor: MessageInterceptor | None = None,
                 recording: Recording | None = None):
        self.tel = tel
        self.store = store
        self.interceptor = interceptor
        self.recording = recording
        self._counters: dict[tuple[str, str, str], int] = defaultdict(int)

    def send(self, sender: SpanHandle, receiver: str, message_type: str, payload: Any, *, correlation_id: str,
             depends_on: list[str] | None = None) -> Envelope:
        key = (sender.trace_id, sender.agent_id, message_type)
        self._counters[key] += 1
        call_key = f"{sender.agent_id}/send:{message_type}#{self._counters[key]}"
        message_id = new_id()
        data = to_jsonable(payload)
        with self.tel.span(
            f"send:{message_type}",
            agent_id=sender.agent_id,
            operation=f"send:{message_type}",
            kind="message.send",
            input={"receiver": receiver, "message_type": message_type},
            call_key=call_key,
            depends_on=depends_on or [],
            attributes={"message_id": message_id, "receiver_agent_id": receiver, "correlation_id": correlation_id,
                        # instrumentation fact: the sender declared its output before this handoff
                        "sender_output_recorded": bool(getattr(sender, "output_recorded", False))},
        ) as sp:
            live = True
            if self.recording is not None:
                n_live = len(self.recording.live_keys)
                data = self.recording.decide_message(call_key, data)
                live = len(self.recording.live_keys) > n_live
            if live and self.interceptor is not None:
                data = self.interceptor.before_send(
                    SendContext(sender.trace_id, sender.agent_id, receiver, message_type, call_key, data, sp.span_id)
                )
            carrier: dict[str, str] = {}
            _PROP.inject(carrier)  # current span == send span
            sp.set_output(data)
            sp.event("message.send", message_id=message_id, receiver=receiver, message_type=message_type)
            sender.event("handoff", to=receiver, message_id=message_id, message_type=message_type)
            self.tel.record_message(  # ADR-003
                {
                    "message_id": message_id,
                    "trace_id": sender.trace_id,
                    "sender_agent_id": sender.agent_id,
                    "receiver_agent_id": receiver,
                    "send_span_id": sp.span_id,
                    "correlation_id": correlation_id,
                    "message_type": message_type,
                    "sent_at": utc_now_iso(),
                    "payload": safe_payload(data),
                }
            )
            return Envelope(message_id, sender.agent_id, receiver, message_type, correlation_id, carrier, data, sp.span_id)

    def receive(self, receiver: SpanHandle, env: Envelope) -> tuple[Any, str]:
        if env.receiver != receiver.agent_id:
            raise ValueError(f"message for {env.receiver} delivered to {receiver.agent_id}")
        remote_ctx = otel_trace.get_current_span(_PROP.extract(env.carrier)).get_span_context()
        with self.tel.span(
            f"receive:{env.message_type}",
            agent_id=receiver.agent_id,
            operation=f"receive:{env.message_type}",
            kind="message.receive",
            links=[(remote_ctx, {"relation": "message", "message_id": env.message_id})],
            depends_on=[env.send_span_id],
            attributes={"message_id": env.message_id, "sender_agent_id": env.sender, "correlation_id": env.correlation_id},
        ) as sp:
            sp.set_output(env.payload)
            sp.event("message.receive", message_id=env.message_id, sender=env.sender)
            self.tel.record_message_received(env.message_id, receiver.trace_id, sp.span_id, utc_now_iso())
            receiver.add_dependencies([sp.span_id])
            return env.payload, sp.span_id
