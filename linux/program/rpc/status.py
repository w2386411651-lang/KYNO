
import gzip, json, sys
from pathlib import Path
from interface_metrics.desktop import root_path
from interface_metrics.io import Invalid
from interface_metrics.score_operations import operation_state, status, waiting_scores

def overview(root):
    items = waiting_scores(root)
    current = status(root)
    waiting = [{"operation": q["operation"], "metric": q["metric"], "scope": q.get("scope")}
               for q in items if q["operation"] != current.get("operation")]
    if waiting:
        current["queue"] = waiting
    return current

import re
def status_reply(root, operations):
    current = overview(root)
    if not isinstance(operations, list) or len(operations) > 16:
        raise Invalid("invalid_manual_request")
    if operations:
        confirmed, receipts = {}, {}
        for op in operations:
            if not isinstance(op, str) or not re.fullmatch("[a-f0-9]{32}", op):
                raise Invalid("invalid_manual_request")
            found = operation_state(root, op)
            confirmed[op] = found.get("state") if found else None
            if found:
                receipts[op] = {k:v for k,v in found.items() if k != "queue"}
        current["queried"] = confirmed
        current["receipts"] = receipts
    return current

try:
    payload = json.loads(gzip.decompress(sys.stdin.buffer.read()))
    if payload.get("action") != "status":
        raise Invalid("invalid_action")
    print(json.dumps(status_reply(root_path(payload["root"]), payload.get("operations", [])), allow_nan=False))
except Invalid as exc:
    print(json.dumps({"reason": str(exc)}))
    sys.exit(1)
