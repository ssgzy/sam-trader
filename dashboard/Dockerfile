FROM nginx:1.29-alpine

COPY nginx-main.conf /etc/nginx/nginx.conf
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --chown=nginx:nginx dist/ /usr/share/nginx/html/

USER nginx
EXPOSE 8088
HEALTHCHECK --interval=20s --timeout=3s --retries=3 \
  CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8088/healthz"]

ENTRYPOINT []
CMD ["nginx", "-g", "daemon off;"]
