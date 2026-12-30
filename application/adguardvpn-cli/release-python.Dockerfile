ARG base_image=grinch27/adguardvpn-cli:release
FROM ${base_image}
LABEL org.opencontainers.image.source="https://github.com/Grinch27/docker-builder"
RUN apk add --no-cache python3
COPY generate.py login.py /opt/adguard-setup/
ENTRYPOINT ["python3", "-I", "-u", "/opt/adguard-setup/generate.py"]
