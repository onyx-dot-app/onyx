from scripts.transform_openapi_for_docs import PUBLIC_TAG, transform_openapi


def test_schemas_keep_the_input_order() -> None:
    names = [f"Schema{i:02d}" for i in range(40)]
    input_spec = {
        "paths": {
            f"/{name}": {
                "get": {
                    "tags": [PUBLIC_TAG],
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": f"#/components/schemas/{name}"}
                                }
                            }
                        }
                    },
                }
            }
            for name in names
        },
        "components": {
            "schemas": {
                name: {"type": "object"} for name in [*reversed(names), "Unused"]
            }
        },
    }

    schemas = transform_openapi(input_spec)["components"]["schemas"]

    assert list(schemas) == list(reversed(names))
