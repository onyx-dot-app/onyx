package provider

import (
	"context"

	"github.com/hashicorp/terraform-plugin-framework-validators/int64validator"
	"github.com/hashicorp/terraform-plugin-framework/attr"
	"github.com/hashicorp/terraform-plugin-framework/diag"
	"github.com/hashicorp/terraform-plugin-framework/path"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema"
	"github.com/hashicorp/terraform-plugin-framework/schema/validator"
	"github.com/hashicorp/terraform-plugin-framework/tfsdk"
	"github.com/hashicorp/terraform-plugin-framework/types"
)

func resolveWriteOnly[T attr.Value](
	ctx context.Context,
	config tfsdk.Config,
	woPath path.Path,
	stored T,
	diags *diag.Diagnostics,
) T {
	value, _ := resolveWriteOnlySource(ctx, config, woPath, stored, diags)
	return value
}

func resolveWriteOnlySource[T attr.Value](
	ctx context.Context,
	config tfsdk.Config,
	woPath path.Path,
	stored T,
	diags *diag.Diagnostics,
) (value T, fromWriteOnly bool) {
	var writeOnly T
	diags.Append(config.GetAttribute(ctx, woPath, &writeOnly)...)
	if diags.HasError() || writeOnly.IsNull() || writeOnly.IsUnknown() {
		return stored, false
	}
	return writeOnly, true
}

// writeOnlyVersionAttribute builds the rotation counter that pairs with a
// write-only secret.
//
// Terraform cannot diff a value it never stores, so changing a `_wo` secret on
// its own plans nothing. Raising this counter is what produces the diff that
// makes the next apply send the current value.
func writeOnlyVersionAttribute(secretAttr string) schema.Int64Attribute {
	return schema.Int64Attribute{
		Optional: true,
		MarkdownDescription: "Rotation counter for `" + secretAttr + "`. Terraform never stores a " +
			"write-only value and so cannot tell that the secret changed; raise this number to make " +
			"the next apply send the current one. Do not derive it from the secret itself — unlike " +
			"the secret, this number is kept in state.",
		Validators: []validator.Int64{
			int64validator.AlsoRequires(path.MatchRoot(secretAttr)),
		},
	}
}

func writeOnlyVersionChanged(plan, state types.Int64) bool {
	return !plan.Equal(state)
}

func writeOnlyDescription(secretAttr string) string {
	return " Prefer `" + secretAttr + "_wo`, which keeps the value out of state entirely; the two " +
		"cannot be set together."
}

func eitherAttributeIsSet(stored, writeOnly attr.Value) (set bool, known bool) {
	storedSet, storedKnown := attributeIsSet(stored)
	writeOnlySet, writeOnlyKnown := attributeIsSet(writeOnly)
	if (storedKnown && storedSet) || (writeOnlyKnown && writeOnlySet) {
		return true, true
	}
	return false, storedKnown && writeOnlyKnown
}

// privateStateWriter and privateStateReader mirror the private-state methods on
// the framework's request and response types. Those live in an internal
// package, so the concrete type cannot be named here.
type privateStateWriter interface {
	SetKey(ctx context.Context, key string, value []byte) diag.Diagnostics
}

type privateStateReader interface {
	GetKey(ctx context.Context, key string) ([]byte, diag.Diagnostics)
}

func markWriteOnlySource(ctx context.Context, private privateStateWriter, key string, fromWriteOnly bool) diag.Diagnostics {
	value := []byte("false")
	if fromWriteOnly {
		value = []byte("true")
	}
	return private.SetKey(ctx, key, value)
}

func writeOnlySourceMarked(ctx context.Context, private privateStateReader, key string, diags *diag.Diagnostics) bool {
	raw, getDiags := private.GetKey(ctx, key)
	diags.Append(getDiags...)
	return string(raw) == "true"
}
