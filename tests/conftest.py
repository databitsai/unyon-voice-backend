import os

# Ambiente de prueba: sin BD, sin OpenAI, CORE-UNYON simulado.
os.environ.setdefault("VC_CORE_UNYON_API_URL", "http://core.test")
os.environ.setdefault("VC_CORE_UNYON_API_KEY", "test-key")
os.environ.setdefault("VC_OPENAI_API_KEY", "sk-test")
