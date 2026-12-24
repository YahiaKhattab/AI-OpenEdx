"""A small lecture with hand-written questions, so the quiz can be tried without an AI key."""

COURSE = {"course_id": "DEMO", "course_name": "Demo: Algorithms"}
TITLE = "Searching and sorting"
TOPICS = ["Binary Search", "Merge Sort"]

TEXT = """Binary search finds a value in a sorted list. It compares the value with the middle item.
If the value is smaller, the search continues in the left half. If it is larger, it continues in the right half.
Every comparison removes half of the remaining items, so the number of comparisons grows logarithmically with the
length of the list. Binary search only works when the list is sorted, because the comparison with the middle item
must tell which half can be ignored. The search ends when the value is found or when no items remain.

Merge sort is a divide and conquer algorithm. It splits the list into two halves, sorts each half with merge sort,
and merges the two sorted halves into one sorted list. The splitting stops when a part holds one item, because a
single item is already sorted. Merging repeatedly takes the smaller of the two front items. Merge sort is stable:
equal items keep their original order. Its running time stays the same for sorted and unsorted input, but it needs
extra memory for the merged lists. Sorting a list once pays off when many binary searches follow."""


def _question(topic, level, question, right, wrong, explanation):
    return {"topic": topic, "level": level, "question": question, "right": right, "wrong": wrong,
            "explanation": explanation}


QUESTIONS = [
    _question("Binary Search", 1, "What must be true about a list before binary search can be used?",
              "The list is sorted", ["The list is short", "The list has no gaps", "The list is empty"],
              "Only in a sorted list does the middle item tell which half can be ignored."),
    _question("Binary Search", 2, "Which item does binary search compare with the value first?",
              "The middle item of the list", ["The first item of the list", "The last item of the list", "The smallest item of the list"],
              "Binary search always starts in the middle, so one comparison can rule out half of the list."),
    _question("Binary Search", 2, "The value is smaller than the middle item. Where does binary search continue?",
              "In the left half of the list", ["In the right half of the list", "At the end of the list", "In both halves of the list"],
              "In a sorted list, everything smaller than the middle item is in the left half."),
    _question("Binary Search", 3, "When does binary search end without finding the value?",
              "When no items remain to be searched", ["When the first comparison fails", "When it reaches the last item", "When two items are equal"],
              "Each step removes half of the items. When nothing remains, the value is not in the list."),
    _question("Binary Search", 3, "Why does binary search need so few comparisons, even in a long list?",
              "Each comparison removes half of the remaining items", ["Each comparison sorts part of the remaining items",
              "Each comparison checks several items at once", "Each comparison skips all of the equal items"],
              "Halving the list at every step makes the number of comparisons grow logarithmically."),
    _question("Binary Search", 4, "A student runs binary search on an unsorted list and it misses a value that is in the list. What explains this result?",
              "The comparison ruled out a half that still held the value", ["The comparison changed the order of the items in the list",
              "The search compared the value with too many of the items", "The search stopped before it made its first comparison"],
              "Without sorted items, the middle item does not tell which half can be ignored, so the wrong half may be dropped."),
    _question("Binary Search", 5, "An application searches the same unsorted list many times. Considering the cost of sorting, which approach is most sensible?",
              "Sort the list once, then use binary search for every request", ["Use binary search directly, because sorting is never needed",
              "Sort the list again before every search, to keep it correct", "Avoid sorting, because it always costs more than searching"],
              "The cost of sorting is paid once, and every later search benefits from halving the list."),
    _question("Merge Sort", 1, "What does merge sort do with the list first?",
              "It splits the list into two halves", ["It removes the largest item", "It reverses the whole list", "It compares the end items"],
              "Merge sort is a divide and conquer algorithm. Dividing comes first."),
    _question("Merge Sort", 1, "What kind of algorithm is merge sort?",
              "A divide and conquer algorithm", ["A search algorithm", "A random algorithm", "A counting algorithm"],
              "It divides the list, solves the smaller parts, and combines the results."),
    _question("Merge Sort", 1, "What does merge sort need besides the list itself?",
              "Extra memory for the merged lists", ["A second list to compare with", "A list that is already sorted", "A value to search for"],
              "Merging writes the items into a new list, which takes extra memory."),
    _question("Merge Sort", 2, "Which part of a list does merge sort leave whole?",
              "A part with a single item", ["A part with equal items", "A part from the left half", "A part with large items"],
              "A single item is already sorted, so the splitting stops there."),
    _question("Merge Sort", 2, "When does merge sort stop splitting a list?",
              "When a part holds one item", ["When a part holds equal items", "When a part is half sorted", "When a part holds ten items"],
              "A single item is already sorted, so there is nothing left to split."),
    _question("Merge Sort", 2, "What happens after both halves are sorted?",
              "They are merged into one sorted list", ["They are split into smaller parts", "They are compared and discarded", "They are searched for equal items"],
              "Merging the two sorted halves produces the final sorted list."),
    _question("Merge Sort", 3, "How does the merge step decide which item comes next?",
              "It takes the smaller of the two front items", ["It takes the larger of the two last items",
              "It takes the middle item of both halves", "It takes any item from the longer half"],
              "Both halves are sorted, so the smallest remaining item is always at the front of one of them."),
    _question("Merge Sort", 3, "What does it mean that merge sort is stable?",
              "Equal items keep their original order", ["Equal items are removed from the list",
              "The list never needs extra memory", "The list is never split unevenly"],
              "A stable sorting algorithm does not swap items that compare as equal."),
    _question("Merge Sort", 4, "A list of orders is sorted by date and then by customer with merge sort. Why do each customer's orders stay in date order?",
              "Merge sort is stable, so equal customers keep their earlier order", ["Merge sort compares the dates again while it merges the customers",
              "Merge sort leaves the list unchanged when it was sorted before", "Merge sort splits the list by date before it sorts the customers"],
              "Orders of one customer compare as equal in the second sort, and a stable algorithm keeps their order."),
    _question("Merge Sort", 5, "A device has very little free memory and receives lists that are already almost sorted. What is the main argument against merge sort here?",
              "It needs extra memory and gains nothing from the existing order", ["It fails on sorted input and returns the items in reverse",
              "It loses equal items whenever most of the list is sorted", "It cannot split a list that is already in the right order"],
              "Merge sort needs memory for the merged lists, and its running time is the same for sorted input."),
]
