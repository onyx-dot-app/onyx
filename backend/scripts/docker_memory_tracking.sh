#!/bin/bash


OUTPUT_FILE="./docker_stats.log"
if [ $# -ge 1 ]; then
    OUTPUT_FILE="$1"
fi

INTERVAL_SECONDS=600  # 10 minutes

touch "$OUTPUT_FILE"

echo "Docker stats will be collected every 10 minutes and saved to $OUTPUT_FILE"
echo "Press Ctrl+C to stop the script"

cleanup() {
    echo -e "\nStopping docker stats collection"
    exit 0
}

trap cleanup SIGINT SIGTERM

while true; do
    echo -e "\n--- Docker Stats: $(date) ---" >> "$OUTPUT_FILE"
    
    # Run docker stats for a single snapshot (--no-stream ensures it runs once)
    docker stats --no-stream --all >> "$OUTPUT_FILE"
    
    echo "Stats collected at $(date). Next collection in 10 minutes."
    sleep $INTERVAL_SECONDS
done
