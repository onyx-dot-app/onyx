from fastapi import APIRouter, FastAPI

from onyx.main import use_route_function_names_as_operation_ids


def test_operation_ids_are_function_names_and_unique() -> None:
    def shared_handler() -> None:
        return None

    def list_items() -> None:
        return None

    router = APIRouter()
    router.add_api_route("/items", list_items, methods=["GET"])
    router.add_api_route("/first", shared_handler, methods=["POST"])
    router.add_api_route("/second", shared_handler, methods=["POST"])
    app = FastAPI()
    app.include_router(router)

    use_route_function_names_as_operation_ids(app)

    operation_ids = [
        operation["operationId"]
        for path_item in app.openapi()["paths"].values()
        for operation in path_item.values()
    ]
    assert "list_items" in operation_ids
    assert len(operation_ids) == len(set(operation_ids)) == 3
