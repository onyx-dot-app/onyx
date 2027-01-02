#!/bin/sh
# Entrypoint script for supervisord

exec python -m onyx.background.supervisord_preload \
    --nodaemon --configuration /etc/supervisor/conf.d/supervisord.conf
