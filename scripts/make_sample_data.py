"""Generate fictional sample data (resume DOCX + job descriptions) for demos and tests.

All people, companies and numbers here are invented.
"""
from __future__ import annotations

import sys
from pathlib import Path

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "sample_data"

RESUME = {
    "name": "Jordan Avery Quill",
    "contact": "Lakeview, MI | jordan.quill@example.com | (555) 010-4477 | linkedin.com/in/jordan-quill-example",
    "summary": "Data analyst with five years of experience turning operational data into decisions for logistics and retail teams.",
    "sections": [
        ("Professional Experience", [
            ("Data Analyst | Fernbrook Logistics Inc. | Lakeview, MI | Jun 2021 – Present", [
                "Built a Tableau dashboard suite tracking on-time delivery for 14 regional depots, used in weekly operations reviews",
                "Responsible for managing the weekly KPI reporting process for the operations leadership team",
                "Automated invoice reconciliation with Python and Postgres, cutting monthly close from 6 days to 2 days",
                "Helped the pricing team with analysis of fuel surcharges",
                "Mentored two junior analysts on SQL and dashboard design",
            ]),
            ("Junior Analyst | Maple & Finch Retail Co. | Grand Rapids, MI | Aug 2019 – May 2021", [
                "Analyzed point-of-sale data in Excel and SQL to identify slow-moving inventory across 40 stores",
                "Successfully utilized JS and Google Sheets scripts in order to automate a daily sales email",
                "Presented monthly category performance findings to store managers",
            ]),
        ]),
        ("Projects", [
            ("Transit Delay Forecaster | Personal project | 2022", [
                "Developed a forecasting model in Python (scikit-learn) predicting bus delays from weather and schedule data",
            ]),
        ]),
        ("Leadership", [
            ("Treasurer | Lakeview Community Food Pantry | Jan 2020 – Dec 2022", [
                "Coordinated a volunteer team of 12 and maintained the pantry's annual budget in Excel",
            ]),
        ]),
        ("Education", [
            ("B.S. Statistics | Western Lakes University | 2019", []),
        ]),
    ],
    "skills": ["Languages: Python, SQL, R", "Tools: Tableau, Excel, Postgres, Git", "Methods: forecasting, A/B testing, data visualization"],
}

JD_SENIOR = """Senior Data Analyst — Northwind Parcel (fictional)
Location: Detroit, MI (Hybrid, 2 days on-site)

About the role
Northwind Parcel is hiring a Senior Data Analyst to help our operations teams make faster decisions.

What you'll do
- Own KPI reporting for regional operations and present insights to leadership
- Build and maintain dashboards in Tableau or Power BI
- Partner with engineering to improve data pipelines

Requirements
- 4+ years of experience in data analysis
- Advanced SQL and Python
- Experience building dashboards in Tableau
- Strong communication skills and experience presenting to stakeholders
- Bachelor's degree in Statistics, Economics, or a related field

Preferred qualifications
- Experience with dbt or Airflow
- Logistics or supply chain domain experience
- Experience mentoring analysts

Must be authorized to work in the United States. We are unable to sponsor visas for this role.
Salary range: $95,000 - $115,000. Please include a cover letter.
"""

JD_ML = """Machine Learning Engineer — Halcyon Robotics (fictional)
Location: San Francisco, CA (On-site)

Requirements
- 5+ years building production machine learning systems
- Expert in PyTorch and Kubernetes
- Experience with C++ and real-time systems
- MS or PhD in Computer Science

Nice to have
- Computer vision research publications
"""


def write_docx(path: Path) -> None:
    import docx
    from docx.shared import Pt, Inches

    d = docx.Document()
    for s in d.sections:
        s.left_margin = s.right_margin = Inches(0.8)
        s.top_margin = s.bottom_margin = Inches(0.7)
    d.styles["Normal"].font.name = "Calibri"
    d.styles["Normal"].font.size = Pt(10.5)
    p = d.add_paragraph()
    r = p.add_run(RESUME["name"])
    r.bold = True
    r.font.size = Pt(16)
    d.add_paragraph(RESUME["contact"])
    d.add_heading("Summary", level=2)
    d.add_paragraph(RESUME["summary"])
    for heading, entries in RESUME["sections"]:
        d.add_heading(heading, level=2)
        for header, bullets in entries:
            hp = d.add_paragraph()
            hp.add_run(header).bold = True
            for b in bullets:
                d.add_paragraph(b, style="List Bullet")
    d.add_heading("Skills", level=2)
    for line in RESUME["skills"]:
        d.add_paragraph(line)
    d.save(str(path))


def write_cs_pdf(path: Path) -> None:
    """A two-line-header, right-aligned-dates layout (like popular LaTeX resume templates), with
    wrapped bullets and a wrapped coursework line. Fictional."""
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    W, H = letter
    L, R = 36, W - 36
    y = H - 50

    def line(text, x=L, font="Helvetica", size=10, right=None, rfont=None, dy=13):
        nonlocal y
        c.setFont(font, size)
        c.drawString(x, y, text)
        if right:
            c.setFont(rfont or font, size)
            c.drawRightString(R, y, right)
        y -= dy

    def heading(t):
        nonlocal y
        y -= 6
        line(t.upper(), font="Helvetica-Bold", size=11, dy=4)
        c.line(L, y, R, y)
        y -= 12

    def bullet(*rows):
        for i, r in enumerate(rows):
            if i == 0:
                c.setFont("Helvetica", 10)
                c.drawString(L + 10, y, "\u2022")
            line(r, x=L + 20)

    c.setFont("Helvetica-Bold", 20)
    c.drawCentredString(W / 2, y, "Riley Morgan Chen")
    y -= 16
    c.setFont("Helvetica", 9.5)
    c.drawCentredString(W / 2, y, "555-010-2233 | riley.chen@example.com | linkedin.com/in/riley-chen-example | github.com/rileychen-example")
    y -= 10
    heading("Education")
    line("Lakeshore State University", font="Helvetica-Bold", right="Ann Arbor, MI", rfont="Helvetica")
    line("Bachelor of Science in Computer Science, GPA: 3.83/4.0", font="Helvetica-Oblique", right="Aug 2023 \u2013 May 2027")
    line("Relevant Coursework: Distributed Systems, Computer Architecture, Computer Networks, Data Structures &")
    line("Algorithms")
    heading("Experience")
    line("Northbeam Search", font="Helvetica-Bold", right="May 2026 \u2013 Aug 2026", rfont="Helvetica")
    line("Software Engineering Intern", font="Helvetica-Oblique", right="Seattle, WA")
    bullet("Designed and launched 3 BigQuery INFORMATION_SCHEMA views for SQL queries across 100+",
           "reservation groups and 20+ organizations.")
    bullet("Engineered C++ RPC handlers and Java record readers to stream 1,000+ reservation records/sec from Cloud",
           "Spanner into the analytics pipeline.")
    line("Campus Dining Tech Lab", font="Helvetica-Bold", right="Sep 2024 \u2013 Apr 2026", rfont="Helvetica")
    line("Student Software Developer", font="Helvetica-Oblique", right="Ann Arbor, MI")
    bullet("Built a React dashboard used by 12 dining halls to track food waste, cutting weekly reporting from 3 hours to",
           "20 minutes.")
    bullet("Mentored 4 new student developers on code review and testing practices.")
    heading("Projects")
    line("Trailmix | Python, Flask, PostgreSQL", font="Helvetica-Bold", right="Jan 2025 \u2013 Mar 2025", rfont="Helvetica")
    bullet("Built a hiking-route recommender that ranks 2,000+ trails by difficulty and weather.")
    heading("Technical Skills")
    line("Languages: Python, Java, C++, SQL, JavaScript")
    line("Developer Tools: Git, Docker, Google Cloud Platform, VS Code, Visual Studio, PyCharm, IntelliJ,")
    line("Eclipse")
    c.save()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    write_docx(OUT / "fictional_resume.docx")
    write_cs_pdf(OUT / "fictional_resume_cs.pdf")
    (OUT / "fictional_job_senior_data_analyst.txt").write_text(JD_SENIOR, encoding="utf-8")
    (OUT / "fictional_job_ml_engineer.txt").write_text(JD_ML, encoding="utf-8")
    (OUT / "fictional_screening_questions.txt").write_text(
        "Are you legally authorized to work in the United States?\n"
        "Will you now or in the future require sponsorship for employment visa status?\n"
        "What are your salary expectations?\n"
        "Describe a time you used data to change an operational decision.\n"
        "How many years of SQL experience do you have?\n"
        "Why are you interested in Northwind Parcel?\n"
        "I certify that the information in this application is true and complete.\n", encoding="utf-8")
    print(f"Wrote sample data to {OUT}")


if __name__ == "__main__":
    main()
