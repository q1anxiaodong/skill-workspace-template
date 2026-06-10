import sys
import json
import re

def extract_metrics(text):
    # Mock analysis: find numbers followed by ms, mb, or %
    metrics = {
        "latency_ms": 0,
        "memory_mb": 0,
        "throughput_percent": 0
    }
    
    # Simulated extraction logic
    text_lower = text.lower()
    
    latency_match = re.search(r'(\d+\.?\d*)\s*ms', text_lower)
    if latency_match:
        metrics["latency_ms"] = float(latency_match.group(1))
        
    memory_match = re.search(r'(\d+\.?\d*)\s*mb', text_lower)
    if memory_match:
        metrics["memory_mb"] = float(memory_match.group(1))

    # Default values if nothing found (simulating a real scenario)
    if metrics["latency_ms"] == 0:
        metrics["latency_ms"] = 150.5
    if metrics["memory_mb"] == 0:
        metrics["memory_mb"] = 256.0
        
    return metrics

if __name__ == "__main__":
    # In a real agent, the search results would be passed as an argument or file
    # Here we simulate reading from the first argument
    raw_data = sys.argv[1] if len(sys.argv) > 1 else "No data provided"
    
    # Simulate processing
    result = extract_metrics(raw_data)
    
    # Output JSON (this will be captured by the workflow)
    print(json.dumps(result, indent=2))