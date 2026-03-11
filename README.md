# Hilbert VPC

Visualize VPC subnet fragmentation with a Hilbert curve.

## Setup (uv)

```bash
uv sync
```

## Usage

### Render hilbert curve
```bash
uv run scripts/render_vpc_hilbert.py --vpc-id vpc-0123456789abcdef --region us-east-1
```

Hilbert test render (numbers only):

Options:

- `--size`: output image size in pixels (default 1024)
- `--output`: output file path (default `hilbert.png`)
- `--subnet-id`: limit render to one subnet
- `--include-ips` / `--no-include-ips`: include primary and secondary IPs (default on)
- `--include-prefixes` / `--no-include-prefixes`: include Ipv4Prefixes like /28s (default on)
- `--custom-cidr`: CIDR to grid; used with `--grid-prefix` (repeatable)
- `--grid-prefix`: prefix size for custom grid (ex: 28)

The render covers all CIDR blocks associated with the VPC and draws an outline for each subnet in a distinct color. Single IPs render as black pixels; /28 prefixes render as teal pixels. Custom grids render each sub-prefix in green (free) or red (occupied).

### VPC Stats

```bash
uv run scripts/vpc_stats.py --vpc-id vpc-0123456789abcdef --region us-east-1
```

Output:
```txt
Subnet                     CIDR                  Max IPs      Used  Free IPs  Prefixes  Free /28s
-----------------------------------------------------------------------------------------------
subnet-01234               10.104.92.0/23            507       477        30         0          0
subnet-56789               10.104.94.0/25            123        92        31         0          0
```
