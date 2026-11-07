vcl 4.1;
# M3 Edge cache (Varnish). Cache key = URL. Size limit is set by the runner (-s file,...,SIZE).
# When the storage is full, Varnish evicts the least recently used objects at once,
# so the cache never grows past its limit (nginx only checks every 10 s, see docs/).

backend origin {
    .host = "origin";
    .port = "80";
    .connect_timeout = 3s;          # origin down -> fast 503 instead of a long hang
    .first_byte_timeout = 20s;
    .between_bytes_timeout = 20s;
}

sub vcl_recv {
    if (req.url == "/health") {
        return (synth(200, "ok"));
    }
    unset req.http.Cookie;
    return (hash);
}

sub vcl_hash {
    hash_data(req.url);
    return (lookup);
}

sub vcl_backend_response {
    set beresp.ttl = 1d;           # nothing expires during a run
    set beresp.grace = 0s;
    set beresp.keep = 0s;
}

sub vcl_deliver {
    # a request that waited for the same object being fetched counts as a HIT
    if (obj.hits > 0) {
        set resp.http.X-Cache = "HIT";
    } else {
        set resp.http.X-Cache = "MISS";
    }
}

sub vcl_backend_error {
    set beresp.http.X-Cache = "MISS";
}

sub vcl_synth {
    if (resp.status != 200) {
        set resp.http.X-Cache = "MISS";
    }
}
