import os
import re
import json
import sqlite3
import smtplib
from email.message import EmailMessage
from datetime import datetime
import pandas as pd
from jobspy import scrape_jobs
from google import genai
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_JUSTIFY
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GMAIL_USER = os.getenv("GMAIL_USER", "umeshreddy149@gmail.com")
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "")
AUTO_SEND_EMAIL = False  # Change to True once you verify your first generated PDFs!

client = genai.Client(api_key=GEMINI_API_KEY)

def init_db():
    conn = sqlite3.connect("applied_jobs.db")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            job_url TEXT PRIMARY KEY,
            title TEXT,
            company TEXT,
            location TEXT,
            track TEXT,
            match_score INTEGER,
            status TEXT,
            applied_at TEXT
        )
    """)
    conn.commit()
    return conn

def search_new_jobs():
    searches = [
        ("Werkstudent", "Werkstudent Maschinenbau", "Ingolstadt"),
        ("Werkstudent", "Werkstudent Wasserstoff", "München"),
        ("Werkstudent", "Werkstudent CAD ANSYS", "Ingolstadt"),
        ("Part-Time", "Werkstudent Logistik Aushilfe", "Ingolstadt"),
    ]
    all_jobs = []
    for track, term, loc in searches:
        try:
            df = scrape_jobs(
                site_name=["indeed", "linkedin"],
                search_term=term,
                location=loc,
                results_wanted=10,
                hours_old=24,
                country_indeed="Germany"
            )
            if df is not None and not df.empty:
                df["track"] = track
                all_jobs.append(df)
        except Exception as e:
            print(f"Search warning ({term}): {e}")
    return pd.concat(all_jobs, ignore_index=True) if all_jobs else pd.DataFrame()

def tailor_application(job_row, profile):
    prompt = f"""
    You are an expert German career coach and engineering recruiter.
    Evaluate this job posting for the candidate and generate tailored application materials.

    CANDIDATE PROFILE:
    {json.dumps(profile)}

    JOB TITLE: {job_row.get('title')}
    COMPANY: {job_row.get('company')}
    TRACK: {job_row.get('track')}
    DESCRIPTION: {str(job_row.get('description'))[:3000]}

    Return STRICT JSON with keys:
    - "match_score": integer 0-100 (be realistic; penalize if strict C1 German is mandatory)
    - "reason": 1-sentence explanation
    - "tailored_summary": 3-line CV profile tailored specifically to this job (engineering tone for Werkstudent, reliable/team-oriented tone for Part-Time)
    - "highlighted_skills": comma-separated top skills matching this job
    - "cover_email_subject": clean subject line (e.g., Application: [Job Title] - Chammireddy Umesh Chandra Reddy)
    - "cover_email_body": concise, professional 130-word email/Anschreiben tailored to the company
    """
    resp = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
        config={"response_mime_type": "application/json"}
    )
    return json.loads(resp.text)

def build_tailored_pdf(profile, tailored_data, filename):
    doc = SimpleDocTemplate(filename, pagesize=A4, leftMargin=36, rightMargin=36, topMargin=30, bottomMargin=28)
    name_style = ParagraphStyle("Name", fontSize=15, leading=18, fontName="Helvetica-Bold")
    sub_style = ParagraphStyle("Sub", fontSize=9, leading=12, textColor="#333333")
    sec_style = ParagraphStyle("Sec", fontSize=10.5, leading=13, fontName="Helvetica-Bold", spaceBefore=8, spaceAfter=3)
    body_style = ParagraphStyle("Body", fontSize=9.2, leading=12.5, alignment=TA_JUSTIFY)

    story = [
        Paragraph(profile["name"], name_style),
        Paragraph(f"{profile['location']} | {profile['phone']} | {profile['email']} | {profile['linkedin']}", sub_style),
        Paragraph(f"<b>Availability:</b> {profile['availability']} | <b>Languages:</b> {profile['languages']}", sub_style),
        Spacer(1, 6),
        Paragraph("PROFILE", sec_style),
        Paragraph(tailored_data["tailored_summary"], body_style),
        Paragraph("EDUCATION", sec_style),
    ]
    for edu in profile["education"]:
        story.append(Paragraph(f"• {edu}", body_style))

    story.append(Paragraph("EXPERIENCE", sec_style))
    for exp in profile["experience"]:
        story.append(Paragraph(f"<b>{exp['role']}</b> | {exp['company']} ({exp['dates']})", body_style))
        for b in exp["bullets"]:
            story.append(Paragraph(f"• {b}", body_style))

    story.append(Paragraph("CORE SKILLS", sec_style))
    story.append(Paragraph(tailored_data["highlighted_skills"], body_style))
    doc.build(story)

def send_email_application(to_email, subject, body, pdf_path):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = GMAIL_USER
    msg["To"] = to_email
    msg.set_content(body)
    with open(pdf_path, "rb") as f:
        msg.add_attachment(f.read(), maintype="application", subtype="pdf", filename="Umesh_Chandra_Reddy_CV.pdf")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(GMAIL_USER, GMAIL_APP_PASSWORD)
        smtp.send_message(msg)

def run_agent():
    conn = init_db()
    with open("master_profile.json") as f:
        profile = json.load(f)

    os.makedirs("generated_cvs", exist_ok=True)
    jobs_df = search_new_jobs()
    print(f"[{datetime.now()}] Found {len(jobs_df)} postings.")

    for _, row in jobs_df.iterrows():
        url = str(row.get("job_url", ""))
        if not url or conn.execute("SELECT 1 FROM jobs WHERE job_url=?", (url,)).fetchone():
            continue

        try:
            ai_out = tailor_application(row, profile)
        except Exception as e:
            print(f"AI error on {row.get('title')}: {e}")
            continue

        score = ai_out.get("match_score", 0)
        status = "Skipped (Low Match)"

        if score >= 75:
            safe_company = re.sub(r"[^a-zA-Z0-9]", "_", str(row.get("company", "Company")))[:25]
            pdf_path = f"generated_cvs/CV_{safe_company}_{datetime.now().strftime('%Y%m%d')}.pdf"
            build_tailored_pdf(profile, ai_out, pdf_path)

            emails = re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", str(row.get("description", "")))
            if emails and AUTO_SEND_EMAIL and GMAIL_APP_PASSWORD:
                send_email_application(emails[0], ai_out["cover_email_subject"], ai_out["cover_email_body"], pdf_path)
                status = f"Auto-Emailed ({emails[0]})"
            else:
                status = f"Tailored & Ready ({pdf_path})"

        conn.execute(
            "INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (url, row.get("title"), row.get("company"), row.get("location"), row.get("track"), score, status, datetime.now().isoformat())
        )
        conn.commit()
        print(f" -> [{score}/100] {row.get('title')} @ {row.get('company')} => {status}")

    # Export readable CSV tracker
    pd.read_sql_query("SELECT * FROM jobs ORDER BY applied_at DESC", conn).to_csv("applications_log.csv", index=False)

if __name__ == "__main__":
    run_agent()
