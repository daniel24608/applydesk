# ApplyDesk for hosting: Python, a LaTeX engine for the resume PDFs, and gunicorn.
FROM python:3.12-slim

# pdflatex plus the packages Jake's resume template uses (fullpage, titlesec, enumitem, lmodern, glyphtounicode).
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      texlive-latex-base texlive-latex-recommended texlive-latex-extra texlive-fonts-recommended lmodern \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt gunicorn
COPY applydesk ./applydesk
COPY run.py .

# Everything personal (database, master resume, generated PDFs) lives here. Mount a persistent disk at /data,
# or it is erased on every deploy.
ENV APPLYDESK_DATA_DIR=/data \
    APPLYDESK_LATEX_CMD=pdflatex \
    PYTHONUNBUFFERED=1
VOLUME /data

# One worker: SQLite and the in-memory login lockout assume a single process. Threads keep the site responsive
# while a tailoring request (1-3 minutes) runs; the long timeout stops gunicorn killing that request.
CMD ["sh", "-c", "exec gunicorn applydesk.wsgi:app --bind 0.0.0.0:${PORT:-8080} --workers 1 --threads 8 --timeout 600"]
