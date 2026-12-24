# The OpenShell base sandbox plus OpenCV for the photo map.
FROM ghcr.io/nvidia/openshell-community/sandboxes/base:latest
USER root
RUN apt-get update && apt-get install -y --no-install-recommends python3-opencv python3-numpy && rm -rf /var/lib/apt/lists/*
USER sandbox
