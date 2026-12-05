FROM python:3.12-slim
# git: many projects compute their version from it, and some tests call it.
# build-essential: needed by dependencies that compile C extensions.
# less: the pager some test suites page output through (click's does).
RUN apt-get update \
    && apt-get install -y --no-install-recommends git build-essential less \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory '*'
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore \
    PYTHONDONTWRITEBYTECODE=1
# click at cf19179e8e2fd54c601378cec9e0d21bb12b6fb1.
RUN git clone --quiet https://github.com/pallets/click.git /app \
    && git -C /app checkout --quiet --detach cf19179e8e2fd54c601378cec9e0d21bb12b6fb1
WORKDIR /app
RUN python -m pip install --quiet --upgrade pip && python -m pip install --quiet -e . && python -m pip install --quiet --group tests && python -m pip install --quiet pytest
# What the grader needs from the untouched repository, where the agent
# cannot change it.
COPY grade.py /opt/task/grade.py
RUN python /opt/task/grade.py snapshot --repo /app --out /opt/task \
    && chmod -R go-w /opt/task
RUN useradd --create-home agent && chown -R agent:agent /app
