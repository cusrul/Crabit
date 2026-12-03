ARG OPENCODE_BASE
FROM ${OPENCODE_BASE}
USER root
RUN apk --timeout 60 update \
    && apk --timeout 60 add curl \
    && apk fetch --simulate --recursive --url bash build-base cmake git ninja python3 py3-pillow py3-pip sudo \
        > /tmp/crabit-apk-urls \
    && mkdir /tmp/crabit-apks \
    && xargs -P 4 -n 1 sh -ec 'curl -fsSL --connect-timeout 15 --speed-limit 1024 --speed-time 45 --max-time 900 --retry 3 --retry-all-errors --retry-max-time 900 -o "/tmp/crabit-apks/${1##*/}" "$1"' sh < /tmp/crabit-apk-urls \
    && apk --no-network add --no-cache /tmp/crabit-apks/*.apk \
    && rm -rf /tmp/crabit-apks /tmp/crabit-apk-urls /var/cache/apk/* \
    && mkdir -p /etc/sudoers.d \
    && printf 'ALL ALL=(ALL:ALL) NOPASSWD: ALL\n' > /etc/sudoers.d/crabit-workshop \
    && chmod 0440 /etc/sudoers.d/crabit-workshop \
    && visudo -cf /etc/sudoers
COPY --chmod=0555 author-entrypoint.sh /usr/local/bin/crabit-author
ENTRYPOINT ["/usr/local/bin/crabit-author"]
