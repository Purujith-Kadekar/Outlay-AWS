"""
Outlay: Flask API on AWS services (S3, DynamoDB, Lambda, SNS) via LocalStack.

Same REST contract as the SQLite edition, so the React app is identical:

  GET    /api/groups?month=          GET /api/groups/<id>
  POST   /api/groups                 PATCH /api/groups/<id>       DELETE /api/groups/<id>[?receipts=delete]
  GET    /api/receipts?month&group&q
  POST   /api/receipts               (add by hand)
  POST   /api/receipts/upload        (photo -> S3 -> ingestion Lambda -> DynamoDB)
  PATCH  /api/receipts/<id>          DELETE /api/receipts/<id>
  GET    /api/months                 GET /api/summary?month=      GET /api/report.csv?month&group
  GET    /uploads/<file>             receipt photo, streamed from S3
  GET    /api/info                   GET /api/system/storage      GET /health
"""
import os
import re

from dotenv import load_dotenv

load_dotenv()

import aws  # noqa: E402  (must come after load_dotenv, before anything builds a client)
import api  # noqa: E402
from flask import Flask, jsonify  # noqa: E402

try:
    from botocore.exceptions import BotoCoreError, ClientError
except ImportError:  # pragma: no cover
    BotoCoreError = ClientError = None

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024
app.register_blueprint(api.bp)
app.register_blueprint(api.uploads_bp)


@app.errorhandler(api.ApiError)
def _api_error(err):
    body = {"error": err.message}
    body.update(err.extra)
    return jsonify(body), err.status


@app.errorhandler(413)
def _too_big(_err):
    return jsonify({"error": "That photo is over 15 MB. Try a smaller one."}), 400


@app.errorhandler(404)
def _not_found(_err):
    return jsonify({"error": "Unknown route."}), 404


if BotoCoreError is not None:
    @app.errorhandler(BotoCoreError)
    @app.errorhandler(ClientError)
    def _storage_error(err):
        app.logger.exception("Storage backend error")
        return jsonify({
            "error": "The server can't reach its storage (DynamoDB/S3). "
                     "Is LocalStack running, and did localstack/init.py create the tables? "
                     "Details: GET /api/system/storage",
            "detail": str(err),
        }), 503


if aws.MOCK and os.environ.get("SEED_DEMO") == "1":
    import seed
    seed.run()


@app.get("/health")
def health():
    return {"status": "ok", "storage": aws.mode()}


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    host = os.environ.get("HOST", "127.0.0.1")  # local only; the Docker image uses gunicorn on 0.0.0.0
    debug = os.environ.get("FLASK_DEBUG", "0").lower() in {"1", "true", "yes", "on"}
    print(f"[outlay] storage: {aws.mode()}"
          + (f" at {aws.ENDPOINT}" if aws.ENDPOINT else "")
          + ("  (in-memory, data is lost when this stops)" if aws.MOCK else ""))
    app.run(host=host, port=port, debug=debug)
