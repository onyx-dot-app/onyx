#!/bin/sh
# Entrypoint script for supervisord

exec /usr/bin/supervisord -c /etc/supervisor/conf.d/supervisord.conf
