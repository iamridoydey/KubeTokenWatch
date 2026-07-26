"""
Core agent logic for KubeTokenWatch — shared by both the CLI (cli.py)
and the HTTP API (app.py) so there is exactly one implementation of
the diagnosis flow.
"""

import json
from groq import Groq

from tools import tools, run_tool
from tracing import tracer, calculate_cost, MODEL, logger, diagnosis_counter, cost_counter, tool_call_counter

client = Groq()  # reads GROQ_API_KEY from the environment

SYSTEM_PROMPT = (
    "You are a Kubernetes SRE assistant. When given information about failed "
    "or unhealthy Kubernetes objects, explain briefly why each one likely "
    "failed, then give a short, numbered list of concrete things to check "
    "or commands to run to fix it. Be concise and practical, not theoretical."
)


def _run_llm_call(messages, span_name, user_id=None, namespace=None):
    """Run one LLM call inside a traced span, tagged with cost + tokens."""
    with tracer.start_as_current_span(span_name) as span:
        try:
            response = client.chat.completions.create(
                model=MODEL, messages=messages, tools=tools, max_tokens=1024
            )
        except Exception as e:
            # Rare case: the model emits malformed tool-call syntax.
            # Retry once without tools so the agent still answers something,
            # rather than crashing the whole request.
            span.set_attribute("llm.tool_call_retry", True)
            response = client.chat.completions.create(
                model=MODEL, messages=messages, max_tokens=1024
            )
        usage = response.usage
        cost = calculate_cost(usage.prompt_tokens, usage.completion_tokens)

        span.set_attribute("llm.model", MODEL)
        span.set_attribute("llm.input_tokens", usage.prompt_tokens)
        span.set_attribute("llm.output_tokens", usage.completion_tokens)
        span.set_attribute("llm.cost_usd", cost)
        if user_id:
            span.set_attribute("llm.user_id", user_id)
        if namespace:
            span.set_attribute("k8s.namespace", namespace)

        cost_counter.add(cost, {"model": MODEL, "user_id": user_id or "unknown"})
        logger.info(
            f"LLM call '{span_name}' completed | model={MODEL} "
            f"input_tokens={usage.prompt_tokens} output_tokens={usage.completion_tokens} "
            f"cost_usd={cost} user_id={user_id} namespace={namespace}"
        )

    return response


def diagnose_namespace(namespace: str = "default", user_id: str = "unknown", question: str = None) -> str:
    """
    Ask the agent to thoroughly check a namespace and return a diagnosis
    + fix list. Every LLM call inside this is traced with cost/tokens.
    """
    if question is None:
        question = (
            f"Thoroughly check namespace '{namespace}' for any failed or "
            f"unhealthy Kubernetes objects and tell me how to fix each one."
        )

    logger.info(f"Diagnosis requested | namespace={namespace} user_id={user_id}")
    diagnosis_counter.add(1, {"namespace": namespace, "user_id": user_id or "unknown"})

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question},
    ]

    response = _run_llm_call(messages, "llm_call", user_id, namespace)
    msg = response.choices[0].message

    if msg.tool_calls:
        messages.append(msg)
        for call in msg.tool_calls:
            args = json.loads(call.function.arguments or "{}")
            tool_call_counter.add(1, {"tool": call.function.name, "namespace": namespace})
            logger.info(f"Tool call | name={call.function.name} args={args}")
            try:
                result = run_tool(call.function.name, args)
            except Exception as e:
                logger.error(f"Tool call failed | name={call.function.name} error={e}")
                result = f"Error running tool {call.function.name}: {e}"
            messages.append(
                {"role": "tool", "tool_call_id": call.id, "content": result}
            )

        response = _run_llm_call(messages, "llm_call_followup", user_id, namespace)
        msg = response.choices[0].message

    logger.info(f"Diagnosis completed | namespace={namespace} user_id={user_id}")
    return msg.content