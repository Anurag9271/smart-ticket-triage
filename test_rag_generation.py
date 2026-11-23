
from rag.retriever import FAQRetriever
from rag.response_generator import SupportResponseGenerator


# Test cases: one supported question and four unsupported questions.
test_cases = [
    {
        "name": "Supported: Duplicate subscription charge",
        "ticket": "Money was deducted from my account twice.",
        "category": "billing",
        "expected": "draft_generated"
    },
    {
        "name": "Unsupported: Annual subscription discounts",
        "ticket": "Do you offer discounts for annual subscriptions?",
        "category": "billing",
        "expected": "escalation_required"
    },
    {
        "name": "Unsupported: Subscription transfer",
        "ticket": "Can I transfer my subscription to another person?",
        "category": "billing",
        "expected": "escalation_required"
    },
    {
        "name": "Unsupported: Cryptocurrency payments",
        "ticket": "Can I pay using cryptocurrency?",
        "category": "billing",
        "expected": "escalation_required"
    },
    {
        "name": "Unsupported: Offline application mode",
        "ticket": "Does your application support offline mode?",
        "category": "technical",
        "expected": "escalation_required"
    }
]


def main():

    print("Initializing FAQ Retriever...")
    retriever = FAQRetriever()

    print("Initializing Response Generator...")
    generator = SupportResponseGenerator()

    passed = 0
    failed = 0

    for index, test_case in enumerate(test_cases, start=1):

        print("\n" + "=" * 65)
        print(f"TEST {index}: {test_case['name']}")
        print("=" * 65)

        ticket = test_case["ticket"]

        print("\nCustomer ticket:")
        print(ticket)

        # Retrieve relevant FAQ documents.
        results = retriever.retrieve(
            query=ticket,
            top_k=3,
            category=test_case["category"]
        )

        # Generate a response using the real Ollama model.
        response = generator.generate(
            ticket=ticket,
            retrieval_results=results
        )

        print("\nRetrieved evidence:")

        evidence = response["evidence"]

        if evidence:
            for item in evidence:
                print(f"\n- FAQ: {item['question']}")
                print(f"  Source: {item['source']}")
                print(f"  Distance: {item['distance']}")
        else:
            print("No relevant evidence found.")

        print("\nActual status:", response["status"])
        print("Expected status:", test_case["expected"])

        if response["draft"]:
            print("\nGenerated response:")
            print(response["draft"])
        else:
            print("\nDraft: None")

        # Compare actual result with expected result.
        if response["status"] == test_case["expected"]:
            print("\nResult: PASS")
            passed += 1
        else:
            print("\nResult: FAIL")
            failed += 1

    print("\n" + "=" * 65)
    print("EVALUATION SUMMARY")
    print("=" * 65)

    print(f"Total tests: {len(test_cases)}")
    print(f"Passed: {passed}")
    print(f"Failed: {failed}")

    if failed == 0:
        print("\nAll evaluation scenarios passed!")
    else:
        print("\nSome scenarios require further investigation.")


if __name__ == "__main__":
    main()
