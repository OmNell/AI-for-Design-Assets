FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 libreoffice-writer libreoffice-impress libreoffice-calc \
    fonts-noto-cjk fonts-liberation2 fonts-crosextra-carlito \
    && rm -rf /var/lib/apt/lists/*
COPY office_converter.py server.py /opt/preview/
ENTRYPOINT ["python3", "-B", "/opt/preview/server.py"]
