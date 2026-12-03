  # BEGIN SAM RESEARCH PHASE 4 LOCATION (managed)
  # The slashless look-alike is deliberately not redirected. Only the exact
  # /api/research/ namespace is routed to the isolated read-only service.
  location = /api/research {
    return 404;
  }

  location ^~ /api/research/ {
    if ($request_method != GET) {
      return 405;
    }

    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;

    # Cloudflare Access authenticates at the edge. The Research API does not
    # need the browser's identity token, cookie, or Authorization header.
    proxy_set_header Authorization "";
    proxy_set_header Cookie "";
    proxy_set_header Cf-Access-Jwt-Assertion "";
    proxy_pass_request_body off;
    proxy_set_header Content-Length "";

    proxy_connect_timeout 2s;
    proxy_read_timeout 8s;
    proxy_send_timeout 5s;
    proxy_pass http://sam_research_api;
    add_header Cache-Control "no-store" always;
  }
  # END SAM RESEARCH PHASE 4 LOCATION (managed)

