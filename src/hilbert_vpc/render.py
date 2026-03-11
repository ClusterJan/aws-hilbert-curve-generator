import argparse
import math
import ipaddress

import boto3
from PIL import Image, ImageDraw

from .hilbert import d2xy
from .ipcalc import cidr_to_range, ip_to_int, merge_ranges


class BlockMap:
    def __init__(self, cidrs):
        blocks = []
        for cidr in cidrs:
            start, end = cidr_to_range(cidr)
            blocks.append((start, end))
        blocks.sort(key=lambda b: b[0])

        self.blocks = []
        offset = 0
        for start, end in blocks:
            size = end - start + 1
            # Align offset to the block's size so Hilbert sub-squares stay square
            if size & (size - 1) == 0 and size > 1:
                offset = (offset + size - 1) & ~(size - 1)
            self.blocks.append(
                {"start": start, "end": end, "offset": offset, "size": size}
            )
            offset += size
        self.total = offset

    def index_for_ip(self, ip_int):
        for block in self.blocks:
            if block["start"] <= ip_int <= block["end"]:
                return block["offset"] + (ip_int - block["start"])
        return None


def _grid_side_for_total(total):
    if total <= 1:
        return 1
    side = 1
    while side * side < total:
        side *= 2
    return side


def _cell_size(size, grid_side):
    if size >= grid_side and size % grid_side == 0:
        return size // grid_side
    return 1


def _index_to_pixel(index, order_bits, grid_side, size):
    x, y = d2xy(order_bits, index)
    if size == grid_side:
        return x, y
    return int(x * size / grid_side), int(y * size / grid_side)


def render_hilbert_test(max_index, size=1024, output="hilbert_test.png"):
    total = max_index + 1
    grid_side = _grid_side_for_total(total)
    order_bits = int(math.log2(grid_side))
    cell_size = _cell_size(size, grid_side)

    img = Image.new("RGB", (size, size), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    for index in range(total):
        px, py = _index_to_pixel(index, order_bits, grid_side, size)
        label = f"{index:04d}"
        draw.text((px + 1, py + 1), label, fill=(0, 0, 0))

        if cell_size > 1:
            max_x = min(size - 1, px + cell_size - 1)
            max_y = min(size - 1, py + cell_size - 1)
            draw.rectangle((px, py, max_x, max_y), outline=(230, 230, 230))

    img.save(output)
    return {
        "max_index": max_index,
        "grid_side": grid_side,
        "output": output,
        "size": size,
    }


def _fetch_vpc_cidrs(ec2, vpc_id):
    resp = ec2.describe_vpcs(VpcIds=[vpc_id])
    vpc = resp["Vpcs"][0]
    cidrs = []
    primary = vpc.get("CidrBlock")
    if primary:
        cidrs.append(primary)
    for assoc in vpc.get("CidrBlockAssociationSet", []):
        state = assoc.get("CidrBlockState", {}).get("State")
        if state == "associated":
            cidr = assoc.get("CidrBlock")
            if cidr and cidr not in cidrs:
                cidrs.append(cidr)
    return cidrs


def _fetch_subnets(ec2, vpc_id, subnet_id=None):
    if subnet_id:
        filters = [{"Name": "subnet-id", "Values": [subnet_id]}]
    else:
        filters = [{"Name": "vpc-id", "Values": [vpc_id]}]
    subnets = []
    paginator = ec2.get_paginator("describe_subnets")
    for page in paginator.paginate(Filters=filters):
        subnets.extend(page.get("Subnets", []))
    return subnets


def _fetch_network_interfaces(ec2, vpc_id, subnet_id=None):
    filters = [{"Name": "vpc-id", "Values": [vpc_id]}]
    if subnet_id:
        filters.append({"Name": "subnet-id", "Values": [subnet_id]})
    paginator = ec2.get_paginator("describe_network_interfaces")
    for page in paginator.paginate(Filters=filters):
        for eni in page.get("NetworkInterfaces", []):
            yield eni


def _collect_occupied_ranges(enis, include_ips, include_prefixes):
    prefix_ranges = []
    ip_ranges = []
    prefix_count = 0
    ip_count = 0
    for eni in enis:
        if include_prefixes:
            for prefix in eni.get("Ipv4Prefixes", []):
                cidr = prefix.get("Ipv4Prefix")
                if cidr:
                    start, end = cidr_to_range(cidr)
                    prefix_ranges.append((start, end))
                    prefix_count += 1
        if include_ips:
            for entry in eni.get("PrivateIpAddresses", []):
                ip = entry.get("PrivateIpAddress")
                if ip:
                    ip_int = ip_to_int(ip)
                    ip_ranges.append((ip_int, ip_int))
                    ip_count += 1
    return (
        merge_ranges(prefix_ranges),
        merge_ranges(ip_ranges),
        prefix_count,
        ip_count,
    )


def _draw_occupied(
    img, ranges, block_map, order_bits, grid_side, size, cell_size, color
):
    pixels = img.load()
    for start, end in ranges:
        for ip_int in range(start, end + 1):
            index = block_map.index_for_ip(ip_int)
            if index is None:
                continue
            px, py = _index_to_pixel(index, order_bits, grid_side, size)
            if cell_size == 1:
                pixels[px, py] = color
            else:
                max_x = min(size - 1, px + cell_size - 1)
                max_y = min(size - 1, py + cell_size - 1)
                for x in range(px, max_x + 1):
                    for y in range(py, max_y + 1):
                        pixels[x, y] = color


def _ranges_intersect(ranges, start, end):
    for r_start, r_end in ranges:
        if r_end < start:
            continue
        if r_start > end:
            return False
        return True
    return False


def _subnet_bbox(cidr, block_map, order_bits, grid_side, size, cell_size):
    start, end = cidr_to_range(cidr)
    min_x = None
    min_y = None
    max_x = None
    max_y = None
    for ip_int in range(start, end + 1):
        index = block_map.index_for_ip(ip_int)
        if index is None:
            continue
        px, py = _index_to_pixel(index, order_bits, grid_side, size)
        if cell_size > 1:
            px2 = min(size - 1, px + cell_size - 1)
            py2 = min(size - 1, py + cell_size - 1)
        else:
            px2 = px
            py2 = py
        if min_x is None or px < min_x:
            min_x = px
        if min_y is None or py < min_y:
            min_y = py
        if max_x is None or px2 > max_x:
            max_x = px2
        if max_y is None or py2 > max_y:
            max_y = py2
    if min_x is None:
        return None
    return min_x, min_y, max_x, max_y


def _subnet_pixel_set(cidr, block_map, order_bits, grid_side, size, cell_size):
    start, end = cidr_to_range(cidr)
    pixels = set()
    for ip_int in range(start, end + 1):
        index = block_map.index_for_ip(ip_int)
        if index is None:
            continue
        px, py = _index_to_pixel(index, order_bits, grid_side, size)
        if cell_size == 1:
            pixels.add((px, py))
        else:
            max_x = min(size - 1, px + cell_size - 1)
            max_y = min(size - 1, py + cell_size - 1)
            for x in range(px, max_x + 1):
                for y in range(py, max_y + 1):
                    pixels.add((x, y))
    return pixels


def _outline_from_pixels(pixels):
    outline = set()
    for x, y in pixels:
        if (x - 1, y) not in pixels:
            outline.add((x, y))
            continue
        if (x + 1, y) not in pixels:
            outline.add((x, y))
            continue
        if (x, y - 1) not in pixels:
            outline.add((x, y))
            continue
        if (x, y + 1) not in pixels:
            outline.add((x, y))
            continue
    return outline


def _iter_subnets(cidr, new_prefix):
    net = ipaddress.ip_network(cidr, strict=False)
    if new_prefix <= net.prefixlen:
        return [str(net)]
    return [str(sub) for sub in net.subnets(new_prefix=new_prefix)]


def render_vpc(
    vpc_id,
    region=None,
    profile=None,
    size=1024,
    output="hilbert.png",
    subnet_id=None,
    include_ips=True,
    include_prefixes=True,
    custom_cidrs=None,
    grid_prefix=None,
):
    session = boto3.Session(profile_name=profile, region_name=region)
    ec2 = session.client("ec2")

    vpc_cidrs = _fetch_vpc_cidrs(ec2, vpc_id)
    if not vpc_cidrs:
        raise RuntimeError("No VPC CIDRs found")

    subnets = _fetch_subnets(ec2, vpc_id, subnet_id=subnet_id)
    if not subnets:
        raise RuntimeError("No subnets found for VPC")

    enis = _fetch_network_interfaces(ec2, vpc_id, subnet_id=subnet_id)
    prefix_ranges, ip_ranges, prefix_count, ip_count = _collect_occupied_ranges(
        enis, include_ips=include_ips, include_prefixes=include_prefixes
    )
    combined_ranges = merge_ranges(prefix_ranges + ip_ranges)

    block_map = BlockMap(vpc_cidrs)
    grid_side = _grid_side_for_total(block_map.total)
    order_bits = int(math.log2(grid_side))
    cell_size = _cell_size(size, grid_side)

    img = Image.new("RGB", (size, size), (245, 245, 245))
    _draw_occupied(
        img,
        prefix_ranges,
        block_map,
        order_bits,
        grid_side,
        size,
        cell_size,
        (0, 128, 128),
    )
    _draw_occupied(
        img,
        ip_ranges,
        block_map,
        order_bits,
        grid_side,
        size,
        cell_size,
        (0, 0, 0),
    )

    draw = ImageDraw.Draw(img)
    palette = [
        (0, 102, 204),
        (204, 102, 0),
        (0, 153, 102),
        (153, 0, 102),
        (102, 0, 204),
        (204, 0, 0),
        (0, 153, 204),
        (153, 102, 0),
        (0, 102, 153),
        (102, 153, 0),
    ]

    pixels = img.load()
    for idx, subnet in enumerate(subnets):
        cidr = subnet.get("CidrBlock")
        if not cidr:
            continue
        pixel_set = _subnet_pixel_set(
            cidr, block_map, order_bits, grid_side, size, cell_size
        )
        if not pixel_set:
            continue
        color = palette[idx % len(palette)]
        outline = _outline_from_pixels(pixel_set)
        for x, y in outline:
            pixels[x, y] = color

    if custom_cidrs and grid_prefix:
        for custom in custom_cidrs:
            for sub_cidr in _iter_subnets(custom, grid_prefix):
                bbox = _subnet_bbox(
                    sub_cidr, block_map, order_bits, grid_side, size, cell_size
                )
                if not bbox:
                    continue
                start, end = cidr_to_range(sub_cidr)
                occupied = _ranges_intersect(combined_ranges, start, end)
                color = (204, 0, 0) if occupied else (0, 153, 0)
                draw.rectangle(bbox, outline=color, width=1)

    img.save(output)

    summary = {
        "vpc_cidrs": vpc_cidrs,
        "subnet_count": len(subnets),
        "prefix_count": prefix_count,
        "ip_count": ip_count,
        "custom_cidrs": custom_cidrs or [],
        "grid_prefix": grid_prefix,
        "total_addresses": block_map.total,
        "grid_side": grid_side,
        "output": output,
    }
    return summary


def main():
    parser = argparse.ArgumentParser(
        description="Render VPC subnets with a Hilbert curve"
    )
    parser.add_argument("--vpc-id", required=True, help="VPC ID to render")
    parser.add_argument("--region", help="AWS region")
    parser.add_argument("--profile", help="AWS profile")
    parser.add_argument("--size", type=int, default=1024, help="Output image size")
    parser.add_argument("--output", default="hilbert.png", help="Output PNG path")
    parser.add_argument("--subnet-id", help="Limit to a single subnet")
    parser.add_argument(
        "--test-max",
        type=int,
        help="Render Hilbert test image for indices 0..max",
    )
    parser.add_argument(
        "--custom-cidr",
        action="append",
        help="CIDR to grid; used with --grid-prefix",
    )
    parser.add_argument(
        "--grid-prefix",
        type=int,
        help="Prefix size for custom grid (ex: 28)",
    )
    parser.add_argument("--include-ips", action="store_true", default=True)
    parser.add_argument("--no-include-ips", action="store_false", dest="include_ips")
    parser.add_argument("--include-prefixes", action="store_true", default=True)
    parser.add_argument(
        "--no-include-prefixes", action="store_false", dest="include_prefixes"
    )
    args = parser.parse_args()

    if args.test_max is not None:
        summary = render_hilbert_test(
            max_index=args.test_max, size=args.size, output=args.output
        )
        print("Test max:", summary["max_index"])
        print("Grid side:", summary["grid_side"])
        print("Output:", summary["output"])
        return

    summary = render_vpc(
        vpc_id=args.vpc_id,
        region=args.region,
        profile=args.profile,
        size=args.size,
        output=args.output,
        subnet_id=args.subnet_id,
        include_ips=args.include_ips,
        include_prefixes=args.include_prefixes,
        custom_cidrs=args.custom_cidr,
        grid_prefix=args.grid_prefix,
    )

    print("VPC CIDRs:", ", ".join(summary["vpc_cidrs"]))
    print("Subnets:", summary["subnet_count"])
    print("Prefixes:", summary["prefix_count"])
    print("IPs:", summary["ip_count"])
    print("Total addresses:", summary["total_addresses"])
    print("Grid side:", summary["grid_side"])
    print("Output:", summary["output"])


if __name__ == "__main__":
    main()
