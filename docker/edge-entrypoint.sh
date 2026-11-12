#!/bin/sh
# 엣지 컨테이너 시작 스크립트
# 1) 이번 실행의 캐시 크기(CACHE_KB)로 Varnish를 시작한다
# 2) 1초마다 캐시 사용량(KB)을 cache_size.log에 적는다 (테스트 C4, 크기 제한 확인)
# 3) 요청마다 한 줄씩 edge.log에 적는다
set -e
mkdir -p /logs /cache
N=/var/lib/varnish/edge

# -s edge=file,경로,크기 : 크기가 고정된 파일 저장 공간 (컨테이너 안이라 새 컨테이너 = 빈 캐시)
# default_ttl 등       : 실험 중 만료 없음
# nuke_limit=1000      : 공간이 모자랄 때 한 번에 지울 수 있는 객체 수
# lru_interval=0       : HIT 때마다 LRU 순서를 바로 갱신 (정확한 LRU)
varnishd -n "$N" -a :80 -f /etc/varnish/edge.vcl \
  -s edge=file,/cache/storage.bin,"${CACHE_KB:-10240}k" \
  -p default_ttl=86400 -p default_grace=0 -p default_keep=0 \
  -p nuke_limit=1000 -p lru_interval=0

# 1초마다: 시간(초) 사용량(KB)
( while true; do
    echo "$(date +%s) $(varnishstat -n "$N" -1 -f SMF.edge.g_bytes | awk '{print int($2/1024)}')"
    sleep 1
  done ) >> /logs/cache_size.log &

# 요청 로그의 칸: 시간, 요청 ID, URL, HIT/MISS, 상태 코드, 바이트, 걸린 시간(마이크로초)
exec varnishncsa -n "$N" -F '%{%s}t %{X-Req-Id}i %U %{X-Cache}o %s %b %D' -w /logs/edge.log
