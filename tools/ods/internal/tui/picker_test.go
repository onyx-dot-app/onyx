package tui

import (
	"testing"
)

var pickerGroups = []PickerGroup{
	{Label: "Group A", Items: []string{"a1", "a2"}},
	{Label: "Group B", Items: []string{"b1"}},
}

func TestFirstSelectableIndex_skipsHeaders(t *testing.T) {
	if got := firstSelectableIndex(buildEntries(pickerGroups)); got != 1 {
		t.Errorf("expected the first item at 1, got %d", got)
	}

	headerOnly := buildEntries([]PickerGroup{{Label: "Group A"}})
	if got := firstSelectableIndex(headerOnly); got != 0 {
		t.Errorf("expected 0 without selectable items, got %d", got)
	}
}
