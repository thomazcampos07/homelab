FROM python:3.13.18-slim-trixie

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY espelho.py .

# Roda como o usuario admin do Pi (uid 1000, via compose), dono de ./data
USER 1000:1000

CMD ["python", "-u", "espelho.py"]
