#!/usr/bin/env python3
"""EXAMPLE ATS benchmark for testing the integration protocol. It is NOT a real ATS and its
score means nothing about how an employer's system will treat your resume.

Protocol: reads JSON from stdin {resume_text, job_description, ...}; writes JSON to stdout
{score, threshold, passed, flags:[{code, message, keyword}]}.

Use it:  APPLYDESK_BENCHMARK_CMD="python tools/example_benchmark.py"
Optional: EXAMPLE_BENCHMARK_THRESHOLD=80
"""
import json
import os
import re
import sys

KEYWORDS = ["SQL", "Python", "Tableau", "PostgreSQL", "JavaScript", "dashboards", "stakeholders", "communication",
            "dbt", "Airflow", "Power BI", "Excel", "forecasting", "A/B testing", "Kubernetes", "PyTorch", "C++"]
STANDARD = {"SUMMARY", "EXPERIENCE", "PROFESSIONAL EXPERIENCE", "WORK EXPERIENCE", "EDUCATION", "SKILLS", "PROJECTS",
            "LEADERSHIP", "LEADERSHIP & ACTIVITIES", "CERTIFICATIONS", "AWARDS"}


def main():
    data = json.load(sys.stdin)
    resume = data.get("resume_text", "")
    jd = data.get("job_description", "")
    wanted = [k for k in KEYWORDS if re.search(r"(?<![A-Za-z])" + re.escape(k) + r"(?![A-Za-z])", jd, re.I)]
    present = [k for k in wanted if re.search(r"(?<![A-Za-z])" + re.escape(k) + r"(?![A-Za-z])", resume, re.I)]
    flags = [{"code": "missing_keyword", "keyword": k, "message": f"Keyword '{k}' from the posting not found."} for k in wanted if k not in present]
    heads = [h.upper() for h in data.get("sections", [])]
    for h in heads:
        if h not in STANDARD:
            flags.append({"code": "nonstandard_heading", "message": f"Heading '{h}' may not be recognized."})
    score = round(100 * (len(present) / len(wanted) if wanted else 1.0) * (0.9 if any(f["code"] == "nonstandard_heading" for f in flags) else 1.0), 1)
    threshold = float(os.environ.get("EXAMPLE_BENCHMARK_THRESHOLD", "75"))
    json.dump({"score": score, "threshold": threshold, "passed": score >= threshold, "flags": flags}, sys.stdout)


if __name__ == "__main__":
    main()
