# syntax=docker/dockerfile:1.7
#
# One image for every Lambda function (docs/pipeline-contract.md). Each function picks its handler with
# image_config.command, e.g. ["bwr.aws.handlers.agent.handler"].
#
# Build (Lambda x86_64; add --platform linux/arm64 if the functions move to Graviton):
#   docker buildx build --platform linux/amd64 --provenance=false -t bwr:local .
#
# Base images are pinned by digest (spec 10, supply chain). To move to a newer base:
#   docker buildx imagetools inspect public.ecr.aws/lambda/python:3.12   # copy the top-level "Digest:"
#   docker buildx imagetools inspect ghcr.io/astral-sh/uv:<version>
# then update the two ARG defaults below in a PR (CODEOWNERS covers this file through infra review).
#
# AppConfig Lambda extension (needed for runtime flags and kill switches; container images can't use layers):
# deploy.yml downloads the extension layer for the Region and passes it as a named build context:
#   docker buildx build --build-context appconfig-extension=build/appconfig-extension ...
# Without it the stage below is empty, and bwr.aws.flags falls back to its defaults (fine for local builds/tests).

ARG BASE_IMAGE=public.ecr.aws/lambda/python:3.12@sha256:6b234c8526762662afc04d3091e8c68db0a8c3b1d3a426a9fa4255383a7f7482
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.8.22@sha256:9874eb7afe5ca16c363fe80b294fe700e460df29a55532bbfea234a0f12eddb1

FROM ${UV_IMAGE} AS uv

# Replaced by `--build-context appconfig-extension=<dir>` (the unzipped extension layer: extensions/, ...).
FROM scratch AS appconfig-extension

FROM ${BASE_IMAGE}

# git: agents and Prepare read git objects (base, head, merge base) from the bare repo in the run bundle.
RUN dnf install -y git-core \
    && dnf clean all \
    && rm -rf /var/cache/dnf

COPY --from=uv /uv /usr/local/bin/uv

ENV UV_PROJECT_ENVIRONMENT=/var/task/.venv \
    UV_PYTHON=/var/lang/bin/python3.12 \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1

WORKDIR /var/task

# Dependencies first (cached until uv.lock changes). blast-radius is a uv workspace member, so its pyproject is
# needed to resolve the workspace.
COPY pyproject.toml uv.lock ./
COPY agents/blast-radius/pyproject.toml agents/blast-radius/pyproject.toml
RUN uv sync --frozen --no-dev --no-install-workspace --no-editable

# The project and the agents (manifests, prompts, rules, agent code; tests and evals are excluded by .dockerignore).
COPY src/ src/
COPY agents/ agents/
RUN uv sync --frozen --no-dev --no-editable \
    && rm -rf /usr/local/bin/uv build src/*.egg-info agents/*/build agents/*/*.egg-info

# The Lambda bootstrap runs /var/lang/bin/python3.12 directly; PYTHONPATH points it at the project environment.
# (PATH only matters for build steps and debugging.)
ENV PATH=/var/task/.venv/bin:${PATH} \
    PYTHONPATH=/var/task/.venv/lib/python3.12/site-packages \
    BWR_AGENTS_DIR=/var/task/agents \
    TREE_SITTER_LANGUAGE_PACK_CACHE_DIR=/opt/bwr/grammars

# Tree-sitter grammars are fetched and checksum-verified at build time, so no Lambda ever downloads at runtime
# (code-parsing functions have no internet route anyway).
RUN mkdir -p /opt/bwr/grammars \
    && python -m blast_radius grammars \
    && chmod -R a+rX /opt/bwr

COPY --from=appconfig-extension / /opt/

# Each function overrides this with image_config.command.
CMD ["bwr.aws.handlers.agent.handler"]
