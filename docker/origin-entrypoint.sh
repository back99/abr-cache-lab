#!/bin/sh
# 원본 컨테이너 시작 스크립트
# 1) tc netem으로 원본의 네트워크에 고정 지연(기본 50ms)과 속도 제한(1Gbps)을 건다
#    → 엣지가 MISS로 원본에 갈 때마다 최소 50ms가 걸린다
# 2) 결과를 netem.txt에 적는다 (실행기가 읽어서 확인한다. 실패하면 실행을 멈춘다)
# 3) nginx를 시작한다
set -e
mkdir -p /logs
if [ "${ORIGIN_DELAY_MS:-50}" != "0" ]; then
  if tc qdisc replace dev eth0 root netem delay "${ORIGIN_DELAY_MS:-50}ms" rate "${ORIGIN_RATE:-1gbit}" limit 100000; then
    echo "netem ok: $(tc qdisc show dev eth0)" > /logs/netem.txt
  else
    echo "NETEM FAILED (see docs: use ORIGIN_DELAY_MS=0 with the python origin fallback)" > /logs/netem.txt
    exit 1
  fi
else
  echo "netem off" > /logs/netem.txt
fi
exec nginx -g 'daemon off;'
