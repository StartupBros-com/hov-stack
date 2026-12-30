## Highlights

- The guide for rented machines now says where to install Python packages, so a job keeps the PyTorch that fits the machine.

## Details

- Put installs in `--setup`, which runs once on each machine before any piece, and add them to the image's own environment in `/venv/main`. A new environment gets another PyTorch, and the image's torchvision then fails to import.
