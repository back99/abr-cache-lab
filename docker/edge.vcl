vcl 4.1;
# M3 엣지 캐시 (Varnish) 설정
#
# 이 파일이 하는 일
# - 시청자의 요청을 받아서, 캐시에 있으면 바로 보내고(HIT), 없으면 원본에서 받아 저장 후 보낸다(MISS).
# - 캐시 키는 URL이다. 예: /s4/clip07/l5/seg012.ts
# - 응답에 X-Cache: HIT 또는 MISS 헤더를 붙인다.
# - 캐시 크기는 여기가 아니라 시작 스크립트(edge-entrypoint.sh)의 -s 옵션으로 정한다.
#   저장 공간이 차면 Varnish가 가장 오래 안 쓴 객체(LRU)를 바로 지운다.
#   그래서 캐시가 제한을 넘지 않는다. (nginx는 10초마다만 확인해서 넘쳤다. docs/design_changes.md)
#
# 요청이 지나가는 순서: vcl_recv → vcl_hash → (캐시에 없으면) 원본 → vcl_backend_response → vcl_deliver

# 원본 서버 (docker compose 안에서 이름이 "origin")
backend origin {
    .host = "origin";
    .port = "80";
    .connect_timeout = 3s;          # 원본이 꺼져 있으면 3초 안에 바로 503 (오래 멈추지 않게)
    .first_byte_timeout = 20s;
    .between_bytes_timeout = 20s;
}

# 1) 요청이 들어왔을 때
sub vcl_recv {
    if (req.url == "/health") {
        return (synth(200, "ok"));   # 실행기가 엣지가 켜졌는지 확인하는 주소
    }
    unset req.http.Cookie;           # 쿠키가 있으면 Varnish가 캐시를 안 쓰므로 지운다
    return (hash);                   # 캐시에서 찾으러 간다
}

# 2) 캐시 키를 정할 때: URL만 쓴다
sub vcl_hash {
    hash_data(req.url);
    return (lookup);
}

# 3) 원본에서 응답을 받았을 때: 하루 동안 보관 (실험 10분 동안 만료되는 일이 없게)
sub vcl_backend_response {
    set beresp.ttl = 1d;
    set beresp.grace = 0s;
    set beresp.keep = 0s;
}

# 4) 시청자에게 보내기 직전: HIT / MISS 표시
#    같은 객체를 다른 요청이 원본에서 받는 동안 기다렸다가 받은 요청도 HIT로 센다
sub vcl_deliver {
    if (obj.hits > 0) {
        set resp.http.X-Cache = "HIT";
    } else {
        set resp.http.X-Cache = "MISS";
    }
}

# 원본 연결에 실패했을 때도 MISS로 표시 (테스트 C5)
sub vcl_backend_error {
    set beresp.http.X-Cache = "MISS";
}

sub vcl_synth {
    if (resp.status != 200) {
        set resp.http.X-Cache = "MISS";
    }
}
