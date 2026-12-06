Validate the network payload at runtime before relying on its fields or values.
---
Look for data received over HTTP, WebSockets, or another network transport. Flag the first place code trusts an unchecked field or value, or the line where a decoder or API wrapper exposes the unchecked payload as a trusted type. This includes incoming requests and responses from internal services.

Runtime validation must establish the properties the code relies on and handle invalid input. A schema parser, framework-enforced request model, or explicit guards can do this. When only one optional field is consumed, a guard for that field can suffice. Accept validation performed by a visible or established framework contract. Allow code to forward opaque data or return it as unknown for callers to validate.

JSON decoding, HTTP status checks, TypeScript generics and assertions, and Python type hints or casts do not validate payloads. Do not infer an unseen validation gap merely from a function parameter or a call to a typed application helper. Skip literals, mocked network data, and data from sources other than the network.

- Flag TypeScript `return (await fetch(url)).json() as Promise<User>`, where callers receive a supposedly valid user.
- Accept `return UserSchema.parse(await response.json())` or `const value: unknown = await response.json()` followed by guards for the fields actually used.
- Flag Python `item = response.json(); return item["price"] * quantity` when the response price is assumed numeric.
- Accept `return Item.model_validate(response.json())` or a FastAPI body parameter declared as a Pydantic model.

For each finding, identify the network read, the relied-on property, and the point where the code assumes it without a check. Do not flag a FastAPI route merely because a validated model supplies its fields.

SDKs/libraries or helper functions that internally handle and/or guarantee validation and whose outputs are understood to static analysis tools should not be re-validated. This includes FastAPI inputs and responses from AI SDKs that guarantee structured output via deserialization into a provided  Pydantic model.

If all the fields of an object are known statically by a python LSP and the code just reshapes that data internally as it passes it around, don't flag it.

Database reasds and JSON serialization/deserialization, even if internal, should involve validation if consuming fields thereof.