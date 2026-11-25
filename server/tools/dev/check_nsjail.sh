#!/bin/bash
echo "=== apt 里有 nsjail 吗 ==="
apt-cache policy nsjail 2>&1 | head -6
echo
echo "=== apt 里有 libseccomp-dev 吗（nsjail 编译依赖） ==="
apt-cache policy libseccomp-dev 2>&1 | head -4
echo
echo "=== nsjail 的 CPU 限制是什么语义 ==="
curl -skS --max-time 25 -o /tmp/nsjail_proto.txt \
  https://raw.githubusercontent.com/google/nsjail/master/proto/config.proto 2>/dev/null
if [ -s /tmp/nsjail_proto.txt ]; then
    grep -n -B3 -A3 "rlimit_cpu\|rlimit_as\|time_limit" /tmp/nsjail_proto.txt | head -30
else
    echo "fetch failed"
fi