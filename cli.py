#!/usr/bin/env python3
"""
KubeTokenWatch CLI.

Usage:
    python cli.py diagnose --namespace default
    python cli.py diagnose --namespace kube-system --user-id alice
"""

import argparse
import sys

from agent import diagnose_namespace
from tracing import shutdown_telemetry


def main():
    parser = argparse.ArgumentParser(
        prog="kubetokenwatch",
        description="Diagnose failed Kubernetes objects and trace the LLM cost of doing so.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    diagnose_parser = subparsers.add_parser(
        "diagnose", help="Scan a namespace for failed objects and get a fix list"
    )
    diagnose_parser.add_argument(
        "--namespace", "-n", default="default", help="Kubernetes namespace to scan"
    )
    diagnose_parser.add_argument(
        "--user-id", "-u", default="cli-user", help="Identifier for cost tracing"
    )

    args = parser.parse_args()

    if args.command == "diagnose":
        print(f"🔍 Scanning namespace '{args.namespace}'...\n")
        try:
            diagnosis = diagnose_namespace(namespace=args.namespace, user_id=args.user_id)
        except Exception as e:
            print(f"❌ Error while diagnosing: {e}", file=sys.stderr)
            shutdown_telemetry()
            sys.exit(1)

        print("=" * 60)
        print(diagnosis)
        print("=" * 60)
        print("\n✅ Done. Cost and trace details are available in SigNoz")
        print("   (service: kube-token-watch)")

        shutdown_telemetry()


if __name__ == "__main__":
    main()