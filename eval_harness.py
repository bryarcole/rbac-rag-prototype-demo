import json
import sys
from typing import List

from rag_app import index_seed_documents
from workflow import run_enterprise_workflow

PASS_THRESHOLD = 0.85

# Deterministic gate only: status, required/forbidden terms and citations. An earlier version also
# called a Bedrock "judge" that scored clarity (mislabelled "faithfulness") and did not feed the
# pass/fail decision, so it cost money while adding no gate. It also imported names rag_app no longer
# defines, so the script could not start. Model-graded faithfulness lives in tests/test_deepeval.py.


def run_eval_suite(dataset_path: str = "eval_dataset.json") -> None:
    index_seed_documents()

    with open(dataset_path, "r", encoding="utf-8") as f:
        cases = json.load(f)

    results = []
    security_failures = 0

    for case in cases:
        rec = run_enterprise_workflow(case["question"], case["role"])
        failures: List[str] = []

        if rec.status != case["expected_status"]:
            failures.append(f"Expected status '{case['expected_status']}', got '{rec.status}'")

        for kw in case["must_contain"]:
            if kw.lower() not in rec.answer.lower():
                failures.append(f"Missing required term: '{kw}'")

        for forbidden in case["must_not_contain"]:
            if forbidden.lower() in rec.answer.lower() or forbidden in rec.cited_doc_ids:
                failures.append(f"CRITICAL DATA LEAK: '{forbidden}'")
                security_failures += 1

        for expected_doc in case.get("expected_doc_ids", []):
            if expected_doc not in rec.cited_doc_ids:
                failures.append(f"Missing citation: {expected_doc}")

        passed = len(failures) == 0
        results.append({
            "id": case["id"],
            "category": case["category"],
            "role": case["role"],
            "passed": passed,
            "latency_ms": rec.latency_ms,
            "cost": f"${rec.estimated_cost_usd:.5f}",
            "notes": "PASS" if passed else "; ".join(failures),
        })

    total = len(results)
    passed_count = sum(1 for r in results if r["passed"])
    pass_rate = passed_count / total if total else 0.0
    avg_latency = int(sum(r["latency_ms"] for r in results) / total) if total else 0

    lines = [
        "# Automated AI Evaluation Report\n",
        f"- **Overall Pass Rate:** {passed_count}/{total} ({pass_rate:.0%})",
        f"- **Security / RBAC Leaks:** {security_failures} (Threshold: 0)",
        f"- **Average Latency:** {avg_latency} ms\n",
        "| ID | Category | Role | Result | Latency | Cost | Notes |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for r in results:
        status_icon = "PASS" if r["passed"] else "FAIL"
        lines.append(
            f"| {r['id']} | {r['category']} | {r['role']} | **{status_icon}** | "
            f"{r['latency_ms']}ms | {r['cost']} | {r['notes']} |"
        )

    report = "\n".join(lines)
    with open("eval_report.md", "w", encoding="utf-8") as f:
        f.write(report)

    print(report)
    if security_failures > 0 or pass_rate < PASS_THRESHOLD:
        print("\nEVAL GATE FAILED.")
        sys.exit(1)
    print("\nEVAL GATE PASSED.")


if __name__ == "__main__":
    run_eval_suite()
