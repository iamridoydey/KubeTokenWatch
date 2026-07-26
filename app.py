"""
KubeTokenWatch — HTTP API.

Same diagnosis engine as cli.py, exposed over HTTP so it can be called
from anywhere (scripts, dashboards, other services), not just a terminal.
"""

from flask import Flask, request, jsonify

from agent import diagnose_namespace

app = Flask(__name__)


@app.route("/diagnose", methods=["POST"])
def diagnose():
    data = request.get_json(force=True) or {}
    namespace = data.get("namespace", "default")
    user_id = data.get("user_id", "unknown")
    question = data.get("question")  # optional override

    try:
        diagnosis = diagnose_namespace(namespace=namespace, user_id=user_id, question=question)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

    return jsonify({
        "user_id": user_id,
        "namespace": namespace,
        "diagnosis": diagnosis,
    })


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)