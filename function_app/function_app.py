"""Azure Function: one queue message from the "Make AI draft" button = one draft in the inquiry's AI Draft folder.

The work is in costing_agent.cloud_job (tested on the laptop); this file only wires the queue to it.
deploy/deploy_function.ps1 copies src/costing_agent next to this file before publishing.
"""
import json
import logging
import os

import azure.functions as func

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("AZURE_USE_IDENTITY", "1")

app = func.FunctionApp()


@app.queue_trigger(arg_name="msg", queue_name="drafts", connection="AzureWebJobsStorage")
def make_draft(msg: func.QueueMessage) -> None:
    from costing_agent.cloud_job import handle
    text = msg.get_body().decode("utf-8", "replace")
    logging.info("draft request (try %s): %s", msg.dequeue_count, text[:300])
    result = handle(text)
    logging.info("draft result: %s", json.dumps(result))
