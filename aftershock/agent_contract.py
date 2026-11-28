"""OpenAPI discovery for a principal's existing gateway tool catalog."""


def openapi_for(catalog):
    paths = {}
    for tool in catalog["tools"]:
        name = tool["name"]
        paths[f"/v1/tools/{name}"] = {"post": {
            "operationId": name.replace(".", "_"),
            "summary": name,
            "security": [{"agentBearer": []}],
            "parameters": [{"name": "Idempotency-Key", "in": "header", "required": True,
                            "schema": {"type": "string", "minLength": 1, "maxLength": 96}}],
            "requestBody": {"required": True, "content": {"application/json": {"schema": {
                "type": "object", "required": ["task_id", "arguments"], "additionalProperties": False,
                "properties": {"task_id": {"type": "string"}, "arguments": tool["input_schema"]},
            }}}},
            "responses": {"200": {"description": "Accepted intent or idempotent replay",
                                "content": {"application/json": {"schema": {
                                    "type": "object", "required": ["principal", "action_id", "result"],
                                    "properties": {"principal": {"type": "string"}, "action_id": {"type": "string"},
                                                   "result": {"type": "object"}},
                                }}}}, "default": {"description": "Gateway rejected the request"}},
        }}
    return {"openapi": "3.1.0", "info": {"title": "AFTERSHOCK agent tools", "version": "1.0.0"},
            "servers": [{"url": "/"}], "paths": paths,
            "components": {"securitySchemes": {"agentBearer": {"type": "http", "scheme": "bearer"}}}}
