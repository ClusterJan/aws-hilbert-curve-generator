import argparse
import ipaddress

import boto3

from hilbert_vpc.ipcalc import cidr_to_range, ip_to_int, merge_ranges


def main():
    parser = argparse.ArgumentParser(description="Print VPC subnet stats")
    parser.add_argument("--vpc-id", required=True)
    parser.add_argument("--region", help="AWS region")
    parser.add_argument("--profile", help="AWS profile")
    args = parser.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    ec2 = session.client("ec2")

    # Fetch subnets
    subnets = []
    for page in ec2.get_paginator("describe_subnets").paginate(
        Filters=[{"Name": "vpc-id", "Values": [args.vpc_id]}]
    ):
        subnets.extend(page.get("Subnets", []))

    # Fetch all ENIs, group by subnet
    enis_by_subnet = {}
    for page in ec2.get_paginator("describe_network_interfaces").paginate(
        Filters=[{"Name": "vpc-id", "Values": [args.vpc_id]}]
    ):
        for eni in page.get("NetworkInterfaces", []):
            sid = eni.get("SubnetId")
            enis_by_subnet.setdefault(sid, []).append(eni)

    print(f"{'Subnet':<26s} {'CIDR':<20s} {'Max IPs':>8s} {'Used':>9s} {'Free IPs':>9s} {'Prefixes':>9s} {'Free /28s':>10s}")
    print("-" * 95)

    for subnet in sorted(subnets, key=lambda s: s.get("CidrBlock", "")):
        cidr = subnet["CidrBlock"]
        subnet_id = subnet["SubnetId"]
        net = ipaddress.ip_network(cidr, strict=False)
        # AWS reserves 5 IPs per subnet (first 4 + last)
        max_ips = max(0, net.num_addresses - 5)

        enis = enis_by_subnet.get(subnet_id, [])
        ip_ranges = []
        prefix_ranges = []
        for eni in enis:
            for entry in eni.get("PrivateIpAddresses", []):
                ip = entry.get("PrivateIpAddress")
                if ip:
                    v = ip_to_int(ip)
                    ip_ranges.append((v, v))
            for prefix in eni.get("Ipv4Prefixes", []):
                p = prefix.get("Ipv4Prefix")
                if p:
                    s, e = cidr_to_range(p)
                    prefix_ranges.append((s, e))

        prefix_count = len(prefix_ranges)

        # Count unique occupied addresses (IPs and prefixes may overlap)
        subnet_start = int(net.network_address)
        subnet_end = int(net.broadcast_address)
        occupied = set()
        for s, e in merge_ranges(ip_ranges + prefix_ranges):
            for ip in range(max(s, subnet_start), min(e, subnet_end) + 1):
                occupied.add(ip)

        used_total = len(occupied)
        free_ips = max_ips - used_total

        # Count free /28s: iterate all /28 sub-prefixes in the subnet
        free_28s = 0
        for sub in net.subnets(new_prefix=28):
            s = int(sub.network_address)
            e = int(sub.broadcast_address)
            if not any(ip in occupied for ip in range(s, e + 1)):
                free_28s += 1
        print(f"{subnet_id:<26s} {cidr:<20s} {max_ips:>8d} {used_total:>9d} {free_ips:>9d} {prefix_count:>9d} {free_28s:>10d}")


if __name__ == "__main__":
    main()
