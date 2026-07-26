"""
Kubernetes diagnostic tool for KubeTokenWatch.

Uses the standard kubeconfig, so it works identically against any cluster
type: kind, minikube, EKS, GKE, AKS.

Design note — why this doesn't hardcode every resource kind:
Kubernetes has 30+ built-in resource kinds plus unlimited custom resources
(CRDs). Writing bespoke per-kind logic for all of them doesn't scale and
breaks the moment a cluster has a CRD we didn't account for.

Instead, this uses the same signal `kubectl get events`. One API call surfaces problems across
every resource kind in the namespace.

"""

from collections import defaultdict

from kubernetes import client, config
from kubernetes.config.config_exception import ConfigException


def _load_k8s_client():
    """Load kubeconfig the same way kubectl does, regardless of cluster type."""
    try:
        config.load_kube_config()  # local kubeconfig (kind, minikube, or any cloud context)
    except ConfigException:
        config.load_incluster_config()  # fallback if the cluster running inside a pod
    return client.CoreV1Api(), client.AppsV1Api(), client.BatchV1Api()


# ---------------------------------------------------------------------------
# Layer 1: comprehensive discovery via Warning events — covers EVERY kind,
# including Services, Ingresses, ConfigMaps, HPAs, custom resources, etc.
# ---------------------------------------------------------------------------
def scan_warning_events(v1, namespace: str) -> list:
    events = v1.list_namespaced_event(
        namespace=namespace, field_selector="type=Warning"
    )

    grouped = defaultdict(lambda: {"count": 0, "messages": []})
    for e in events.items:
        obj = e.involved_object
        key = (obj.kind, obj.name)
        grouped[key]["count"] += e.count or 1
        grouped[key]["reason"] = e.reason
        grouped[key]["messages"].append(e.message)

    findings = []
    for (kind, name), info in grouped.items():
        findings.append({
            "kind": kind,
            "name": name,
            "reason": info.get("reason", "Warning"),
            "occurrences": info["count"],
            "events": info["messages"][-5:],  # last 5 messages
        })
    return findings


# ---------------------------------------------------------------------------
# Layer 2: structured readiness checks for common workload types — adds
# clean numbers on top of what Layer 1 already found.
# ---------------------------------------------------------------------------
def scan_workload_readiness(apps_v1, batch_v1, v1, namespace: str) -> list:
    findings = []

    for pod in v1.list_namespaced_pod(namespace=namespace).items:
        if pod.status.container_statuses:
            for cs in pod.status.container_statuses:
                if cs.restart_count and cs.restart_count > 3:
                    findings.append({
                        "kind": "Pod", "name": pod.metadata.name,
                        "reason": f"High restart count ({cs.restart_count})",
                        "occurrences": cs.restart_count, "events": [],
                    })

    for dep in apps_v1.list_namespaced_deployment(namespace=namespace).items:
        desired, ready = dep.spec.replicas or 0, dep.status.ready_replicas or 0
        if ready < desired:
            findings.append({
                "kind": "Deployment", "name": dep.metadata.name,
                "reason": f"{ready}/{desired} replicas ready", "occurrences": 1, "events": [],
            })

    for sts in apps_v1.list_namespaced_stateful_set(namespace=namespace).items:
        desired, ready = sts.spec.replicas or 0, sts.status.ready_replicas or 0
        if ready < desired:
            findings.append({
                "kind": "StatefulSet", "name": sts.metadata.name,
                "reason": f"{ready}/{desired} replicas ready", "occurrences": 1, "events": [],
            })

    for ds in apps_v1.list_namespaced_daemon_set(namespace=namespace).items:
        desired, ready = ds.status.desired_number_scheduled or 0, ds.status.number_ready or 0
        if ready < desired:
            findings.append({
                "kind": "DaemonSet", "name": ds.metadata.name,
                "reason": f"{ready}/{desired} nodes ready", "occurrences": 1, "events": [],
            })

    for job in batch_v1.list_namespaced_job(namespace=namespace).items:
        if (job.status.failed or 0) > 0:
            findings.append({
                "kind": "Job", "name": job.metadata.name,
                "reason": f"{job.status.failed} failed pod(s)", "occurrences": 1, "events": [],
            })

    for pvc in v1.list_namespaced_persistent_volume_claim(namespace=namespace).items:
        if pvc.status.phase == "Pending":
            findings.append({
                "kind": "PersistentVolumeClaim", "name": pvc.metadata.name,
                "reason": "Stuck in Pending", "occurrences": 1, "events": [],
            })

    return findings


def get_failed_resources(namespace: str = "default") -> list:
    """
    Discover every unhealthy object in a namespace, regardless of kind,
    by combining comprehensive Warning-event discovery (Layer 1, covers
    everything including CRDs) with structured workload readiness checks
    (Layer 2, adds clean numbers for common types).

    Results are merged and de-duplicated by (kind, name).
    """
    v1, apps_v1, batch_v1 = _load_k8s_client()

    merged = {}
    for finding in scan_warning_events(v1, namespace):
        merged[(finding["kind"], finding["name"])] = finding

    for finding in scan_workload_readiness(apps_v1, batch_v1, v1, namespace):
        key = (finding["kind"], finding["name"])
        if key in merged:
            # enrich existing entry with the structured reason instead of duplicating
            merged[key]["reason"] = finding["reason"]
        else:
            merged[key] = finding

    return list(merged.values())


# OpenAI/Groq-style tool schema
tools = [
    {
        "type": "function",
        "function": {
            "name": "get_failed_resources",
            "description": (
                "Discover every unhealthy Kubernetes object in a namespace, "
                "of ANY kind (Pods, Deployments, Services, Ingresses, PVCs, "
                "custom resources, anything), by reading Warning events plus "
                "structured readiness checks. Returns kind, name, reason, and "
                "recent events for each broken object found."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "namespace": {
                        "type": "string",
                        "description": "Kubernetes namespace to scan (default: 'default')",
                    }
                },
                "required": [],
            },
        },
    }
]


def run_tool(name: str, args: dict) -> str:
    """Dispatch a tool call by name."""
    if name == "get_failed_resources":
        namespace = args.get("namespace", "default")
        results = get_failed_resources(namespace)
        if not results:
            return f"No failed or unhealthy objects found in namespace '{namespace}'."
        return str(results)
    return f"Unknown tool: {name}"