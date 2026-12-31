## Highlights

- hov-search works behind a LiteLLM gateway that can change the embedding model: it notices, matches by words only, and makes new vectors for the new model by itself.

## Details

`embed` keeps the name of the model that answered (the gateway's `x-litellm-model-name` reply header) next to the name it asked for. Before, a gateway that started serving another model under the same name had its answers compared with the old model's vectors, which ranks at random, and nothing said so. Moving from a server to a gateway that serves the same model keeps the vectors.
