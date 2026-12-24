# The rest of the add-on image. bundle.py puts it behind addon/build/Dockerfile, so the pinned
# build stages `build` and `runtime` are those of the base image.
FROM build AS addon
# `yes` adds the Speech SDK. Its terms allow it on our own server and in no image that is given
# to anybody, so only `bundle --speech` writes that, and CI never does.
ARG SPEECH=no
RUN if [ "$SPEECH" = yes ]; then \
        uv sync --locked --no-dev --no-build --no-install-project --inexact --extra speech \
        && .venv/bin/python -c 'import azure.cognitiveservices.speech'; \
    fi
COPY addon addon
COPY tools tools
RUN .venv/bin/python -m compileall -q addon tools

FROM runtime
COPY --from=addon /app/.venv /app/.venv
COPY --from=addon /app/addon /app/addon
COPY --from=addon /app/tools /app/tools
WORKDIR /app
# Only root can read the options of the Supervisor. prepare.py gives up root before it serves.
USER 0:0
CMD ["python", "-s", "-m", "addon.supervisor"]
