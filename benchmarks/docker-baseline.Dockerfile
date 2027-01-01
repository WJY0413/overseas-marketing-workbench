FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
WORKDIR /opt/workbench
COPY requirements.txt .
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt && pip check
COPY app ./app
COPY VERSION desktop.py workbench_mcp.py ./
RUN chmod -R a+rX . && python -m compileall -q app && mkdir /profile && chown 10001:10001 /profile && chmod 700 /profile
ENV WORKBENCH_DATA_DIR=/profile DRY_RUN_EMAIL=true PYTHONPATH=/opt/workbench
USER 10001:10001
WORKDIR /profile
EXPOSE 8765
CMD ["python","-m","uvicorn","app.main:app","--host","0.0.0.0","--port","8765","--no-access-log"]
