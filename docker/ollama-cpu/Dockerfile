FROM alpine:3.23@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2

# Alpine packages Ollama's CPU runtime without CUDA/ROCm libraries.
RUN apk add --no-cache ca-certificates ollama=0.13.0-r0

ENV OLLAMA_HOST=0.0.0.0:11434
EXPOSE 11434
ENTRYPOINT ["/usr/bin/ollama"]
CMD ["serve"]
