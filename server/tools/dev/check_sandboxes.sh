#!/bin/bash
echo "=== which ==="
which nsjail isolate 2>&1
echo
echo "=== nsjail 存在吗 ==="
if [ -x "$(which nsjail 2>/dev/null)" ]; then
    nsjail --help 2>&1 | head -3
    echo "version:"
    nsjail --version 2>&1 | head -2
else
    echo "not installed"
fi
echo
echo "=== isolate 版本 ==="
isolate --version 2>&1 | head -2
echo
echo "=== isolate 的 setuid 位 ==="
ls -la /usr/bin/isolate 2>/dev/null
echo
echo "=== subuid/subgid 配置 ==="
grep -c . /etc/subuid /etc/subgid 2>/dev/null
head -3 /etc/subuid 2>/dev/null