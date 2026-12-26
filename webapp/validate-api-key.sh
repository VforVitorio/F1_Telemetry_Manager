#!/bin/sh
# Nginx only substitutes environment variables that are defined.
export F1_API_KEY="${F1_API_KEY:-}"

case "$F1_API_KEY" in
  *[!A-Za-z0-9._~+/=-]*)
    printf '%s\n' 'F1_API_KEY contains characters that cannot be rendered safely in the Nginx template.' >&2
    exit 1
    ;;
esac
