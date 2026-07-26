"""
OpenTelemetry setup for KubeTokenWatch — traces, metrics, AND logs, all
shipped to the same local SigNoz collector.

- Traces: one span per LLM call, tagged with model/user/tokens/cost.
  Powers the "Total LLM Cost Over Time" and "Token Usage" dashboard panels.
- Metrics: two counters — total diagnoses run, and cumulative cost — a
  complementary aggregate view alongside the per-request trace detail.
- Logs: plain, human-readable events (diagnosis started/finished, tool
  errors) shipped to SigNoz's Logs tab, correlated by service name.
"""

import os
import logging

from opentelemetry import trace, metrics
from opentelemetry.sdk.resources import Resource

# --- Traces ---
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

# --- Metrics ---
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter

# --- Logs ---
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter

# --- Shared config ---
OTEL_ENDPOINT = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "localhost:4317")
resource = Resource(attributes={"service.name": "kube-token-watch"})

# =============================================================================
# Traces
# =============================================================================
trace_provider = TracerProvider(resource=resource)
trace_exporter = OTLPSpanExporter(endpoint=OTEL_ENDPOINT, insecure=True)
trace_provider.add_span_processor(BatchSpanProcessor(trace_exporter))
trace.set_tracer_provider(trace_provider)

tracer = trace.get_tracer("kube-token-watch")

# =============================================================================
# Metrics
# =============================================================================
# Use DELTA temporality for counters instead of the default CUMULATIVE.
# Why: the CLI is a brand-new process on every run, so a cumulative counter
# always starts at 0 and reports the same small absolute value each time
# (e.g. "1"). Across separate runs that looks like a flat, unchanging
# sequence, so an Increase/Rate calculation in SigNoz correctly computes
# zero. DELTA temporality instead reports "how much changed since the last
# export," which for a one-shot process is the real, correct increment —
# so separate runs now sum into a real, growing total.
from opentelemetry.sdk.metrics.export import AggregationTemporality
from opentelemetry.sdk.metrics import Counter

metric_exporter = OTLPMetricExporter(
    endpoint=OTEL_ENDPOINT,
    insecure=True,
    preferred_temporality={Counter: AggregationTemporality.DELTA},
)
metric_reader = PeriodicExportingMetricReader(
    metric_exporter,
    export_interval_millis=5000,
)
meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader])
metrics.set_meter_provider(meter_provider)

meter = metrics.get_meter("kube-token-watch")

diagnosis_counter = meter.create_counter(
    "kubetokenwatch.diagnoses.total",
    description="Total number of diagnosis requests run",
)
cost_counter = meter.create_counter(
    "kubetokenwatch.cost.total_usd",
    unit="usd",
    description="Cumulative LLM cost across all diagnoses",
)
tool_call_counter = meter.create_counter(
    "kubetokenwatch.tool_calls.total",
    description="Total number of Kubernetes tool calls made by the agent",
)

# =============================================================================
# Logs
# =============================================================================
logger_provider = LoggerProvider(resource=resource)
log_exporter = OTLPLogExporter(endpoint=OTEL_ENDPOINT, insecure=True)
logger_provider.add_log_record_processor(BatchLogRecordProcessor(log_exporter))

otel_log_handler = LoggingHandler(level=logging.INFO, logger_provider=logger_provider)

logger = logging.getLogger("kube-token-watch")
logger.setLevel(logging.INFO)
logger.addHandler(otel_log_handler)
logger.addHandler(logging.StreamHandler())  # also print to console, useful while developing

# =============================================================================
# Model + pricing config (Groq, Llama 3.3 70B Versatile)
# =============================================================================
# Note: llama-3.1-8b-instant is cheaper but unreliable at tool calling
# (it can emit malformed function-call syntax). 70B is far more reliable.
MODEL = "llama-3.3-70b-versatile"
PRICE_PER_MILLION_INPUT = 0.59   # USD per 1M input tokens
PRICE_PER_MILLION_OUTPUT = 0.79  # USD per 1M output tokens


def calculate_cost(input_tokens: int, output_tokens: int) -> float:
    """Return the real dollar cost of a single LLM call."""
    input_cost = (input_tokens / 1_000_000) * PRICE_PER_MILLION_INPUT
    output_cost = (output_tokens / 1_000_000) * PRICE_PER_MILLION_OUTPUT
    return round(input_cost + output_cost, 8)


def shutdown_telemetry():
    """
    Flush and shut down all telemetry providers.

    Metrics batch on a timer (every 5s) rather than sending immediately like
    traces do. A short-lived process (like the CLI) can exit before that
    timer fires, silently dropping metric data. Call this right before the
    process exits to force everything out first.
    """
    trace_provider.force_flush()
    meter_provider.force_flush()
    logger_provider.force_flush()
    trace_provider.shutdown()
    meter_provider.shutdown()
    logger_provider.shutdown()