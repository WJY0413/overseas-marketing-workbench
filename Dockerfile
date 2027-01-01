FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
WORKDIR /opt/workbench
COPY requirements-py312.lock ./
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements-py312.lock && pip check
COPY app ./app
COPY VERSION desktop.py workbench_mcp.py ./
RUN python -m app.views && python -m compileall -q app && chmod -R a+rX . && mkdir /profile && chown 10001:10001 /profile && chmod 700 /profile
ENV WORKBENCH_DATA_DIR=/profile WORKBENCH_CONTAINER=1 DRY_RUN_EMAIL=true PYTHONPATH=/opt/workbench
USER 10001:10001
WORKDIR /profile
EXPOSE 8765
CMD ["python", "-m", "app.server"]
