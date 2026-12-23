FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd --create-home appuser && mkdir -p data && chown appuser data
USER appuser
CMD ["waitress-serve", "--listen=0.0.0.0:8000", "--call", "app:create_app"]
