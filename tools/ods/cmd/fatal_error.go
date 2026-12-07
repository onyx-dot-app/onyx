package cmd

import "fmt"

func fatalErrorf(format string, args ...any) error {
	return fmt.Errorf(format, args...)
}
