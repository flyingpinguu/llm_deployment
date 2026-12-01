"""Run the shared synthetic cases against HTTP; keyword scores are smoke checks only."""

import argparse
import json
from pathlib import Path
from typing import Any

import httpx

CASES = Path(__file__).resolve().parents[1] / "data/evaluation/cases.json"


def evaluate(url: str) -> dict:
    results: list[dict[str, Any]] = []
    with httpx.Client(base_url=url.rstrip("/"), timeout=60) as client:
        for case in json.loads(CASES.read_text(encoding="utf-8")):
            for attempt in range(case["repeat"]):
                row = {"case_id": case["case_id"], "attempt": attempt + 1}
                try:
                    response = client.post("/generate", json={"prompt": case["prompt"]})
                    row["status"] = response.status_code
                    response.raise_for_status()
                    answer = response.json()
                    matches = [
                        term
                        for term in case["expected_terms"]
                        if term in answer["text"].lower()
                    ]
                    row.update(
                        text=answer["text"],
                        cache_hit=answer["cache_hit"],
                        usage=answer["usage"],
                        cost_usd=answer["cost_usd"],
                        trace_id=answer["trace_id"],
                        matched_terms=matches,
                        keyword_score=len(matches) / len(case["expected_terms"]),
                        passed=len(matches) == len(case["expected_terms"])
                        and (attempt == 0 or answer["cache_hit"]),
                    )
                except httpx.HTTPError as error:
                    row.update(passed=False, error_type=type(error).__name__)
                results.append(row)
    successful = [row for row in results if "keyword_score" in row]
    return {
        "rubric": "Expected-term coverage only; not a policy correctness judgment.",
        "requests": len(results),
        "passed": sum(row["passed"] for row in results),
        "mean_keyword_score": (
            sum(row["keyword_score"] for row in successful) / len(successful)
        )
        if successful
        else None,
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    result = evaluate(parser.parse_args().url)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["passed"] == result["requests"] else 1)


if __name__ == "__main__":
    main()
