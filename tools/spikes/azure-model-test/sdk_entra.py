import os
import sys

from anthropic import AnthropicFoundry  # type: ignore[import-not-found]
from azure.identity import AzureCliCredential, get_bearer_token_provider  # type: ignore[import-not-found]

token_provider = get_bearer_token_provider(AzureCliCredential(), "https://ai.azure.com/.default")
client = AnthropicFoundry(
    azure_ad_token_provider=token_provider,
    base_url=f"https://{os.environ['NAME']}.services.ai.azure.com/anthropic",
)
message = client.messages.create(
    model=sys.argv[1],
    max_tokens=10,
    messages=[{"role": "user", "content": "Reply with the single word ok."}],
)
print(
    "SDK-ENTRA OK",
    message.model,
    message.stop_reason,
    message.usage.input_tokens,
    message.usage.output_tokens,
)
