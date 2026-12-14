# Once this image and the wheels are ready, the preflight runs offline.
FROM almalinux:9@sha256:02df05719ef287ebd0df0a1eedb9172a00bd70703aed7b25660e426b8e0d6047
RUN dnf install -y fribidi && dnf clean all
