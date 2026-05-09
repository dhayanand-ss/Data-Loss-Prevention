import yaml
import httpx

def main():
    with open("fixtures/eval_set.yaml", "r") as f:
        eval_set = yaml.safe_load(f)

    tp, fp, fn, tn = 0, 0, 0, 0

    print(f"{'FIXTURE':<32} | {'EXPECTED':<15} | {'ACTUAL':<15} | {'PASS':<5}")
    print("-" * 75)

    for case in eval_set["expectations"]:
        fixture = case["fixture"]
        expected_class = case["expected_classification"]
        
        resp = httpx.post(
            "http://localhost:8005/pipeline/run",
            json={"gmail_message_id": fixture},
            timeout=60.0
        )
        resp.raise_for_status()
        data = resp.json()
        actual_class = data.get("classification", "error")
        
        passed = expected_class == actual_class
        print(f"{fixture:<32} | {expected_class:<15} | {actual_class:<15} | {'YES' if passed else 'NO'}")
        
        if expected_class == "violation" and actual_class == "violation":
            tp += 1
        elif expected_class == "violation" and actual_class != "violation":
            fn += 1
        elif expected_class != "violation" and actual_class == "violation":
            fp += 1
        elif expected_class != "violation" and actual_class != "violation":
            tn += 1

    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) > 0 else 0.0

    print("\n--- METRICS ---")
    print(f"Precision: {precision:.2f}")
    print(f"Recall:    {recall:.2f}")
    print(f"F1 Score:  {f1:.2f}")

if __name__ == "__main__":
    main()
