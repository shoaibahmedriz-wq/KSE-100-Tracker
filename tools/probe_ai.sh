#!/bin/bash
# One-off: which free, keyless AI endpoints answer, and how fast
BODY='{"model":"openai","messages":[{"role":"system","content":"You are a stock analyst. Answer in 2 sentences."},{"role":"user","content":"OGDC profit rose 53% to Rs 58.5bn on 38% higher sales. Is this a strong quarter?"}],"max_tokens":120}'
for URL in "https://text.pollinations.ai/openai" "https://gen.pollinations.ai/v1/chat/completions" "https://keylessai.thryx.workers.dev/v1/chat/completions"; do
  for M in openai openai-fast; do
    B=$(echo "$BODY" | sed "s/\"model\":\"openai\"/\"model\":\"$M\"/")
    S=$(date +%s.%N)
    R=$(curl -s -m 40 -w "\n%{http_code}" -H "Content-Type: application/json" -H "Origin: https://shoaibahmedriz-wq.github.io" -D /tmp/h.txt -X POST "$URL" -d "$B")
    E=$(date +%s.%N)
    CODE=$(echo "$R" | tail -1); TXT=$(echo "$R" | head -c 400 | tr '\n' ' ')
    echo "== $URL model=$M  http=$CODE  time=$(echo "$E - $S" | bc)s  cors=$(grep -i '^access-control-allow-origin' /tmp/h.txt | tr -d '\r')"
    echo "   $TXT"
  done
done
