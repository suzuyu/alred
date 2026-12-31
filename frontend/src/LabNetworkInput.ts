// Validate the draft locally. The server still owns reservations and checks
// the current host inventory, permissions and other servers on save.
type Interval = { first: number; last: number };
type Field = "domain" | "gateway" | "dynamic" | "pools" | "exclude";

export function ipv4(value: string) {
  const parts = value.split(".");
  if (
    parts.length !== 4 ||
    parts.some((p) => !/^(0|[1-9]\d{0,2})$/.test(p) || Number(p) > 255)
  )
    return undefined;
  return parts.reduce((n, part) => n * 256 + Number(part), 0);
}

export function format(ip: number) {
  return [24, 16, 8, 0].map((shift) => (ip >>> shift) & 255).join(".");
}

function cidr(value: string) {
  const match = /^([^/]+)\/(\d{1,2})$/.exec(value);
  if (!match || Number(match[2]) > 32) return;
  const ip = ipv4(match[1]);
  if (ip === undefined) return;
  const size = 2 ** (32 - Number(match[2]));
  const first = ip - (ip % size);
  return { first, last: first + size - 1, ip, prefix: match[2] };
}

function overlap(a: Interval, b: Interval) {
  const start = Math.max(a.first, b.first),
    end = Math.min(a.last, b.last);
  if (start > end) return;
  return start === end ? format(start) : format(start) + "～" + format(end);
}

export function networkInput(
  candidate: { subnet: string; address: string; docker_id: string },
  domain: string,
  gateway: string,
  dynamic: string,
  ranges: string,
  excluded: string,
) {
  const pools = ranges
    .split(/[,\n]/)
    .filter((a) => a.trim())
    .map((a) => a.split("-").map((v) => v.trim()));
  const exclude = excluded.split(/[,\s]+/).filter(Boolean);
  const errors: Partial<Record<Field, string>> = {};
  const subnet = cidr(candidate.subnet);
  const usable = (ip: number) =>
    subnet && subnet.first < ip && ip < subnet.last;
  const gw = ipv4(gateway);
  const auto = candidate.docker_id === "auto";
  const block = cidr(dynamic);
  const protectedIPs = [ipv4(candidate.address), gw];
  const protectedIn = (r: Interval) =>
    protectedIPs.some(
      (ip) => ip !== undefined && ip >= r.first && ip <= r.last,
    );

  if (domain && !/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$/.test(domain))
    errors.domain =
      "先頭を半角英数字にして、英数字と _ . - の 64 文字以内で入力してください。";
  if (
    gateway &&
    (gw === undefined || !usable(gw) || gateway === candidate.address)
  )
    errors.gateway =
      candidate.subnet +
      " 内で Bridge IP と異なるホスト IP を入力してください。";
  let dynamicRange: Interval | undefined;
  if (dynamic) {
    if (!block || block.first === block.last)
      errors.dynamic =
        "IPv4 と /0～/31 のプレフィックス長を CIDR で入力してください。";
    else if (block.ip !== block.first)
      errors.dynamic =
        "ネットワークアドレスで指定してください（" +
        format(block.first) +
        "/" +
        block.prefix +
        "）。";
    else if (!subnet || block.first < subnet.first || block.last > subnet.last)
      errors.dynamic = candidate.subnet + " 内の範囲を指定してください。";
    else {
      dynamicRange = block;
      if (protectedIn(block))
        errors.dynamic = "Bridge IP または上流 Gateway と重複しています。";
    }
  }
  const fixed: Interval[] = [];
  let total = 0;
  if (ranges.trim() && (!pools.length || pools.length > 64))
    errors.pools = "固定 IP 範囲を 1～64 件指定してください。";
  else
    for (const pair of pools) {
      const [first, last] = pair.map(ipv4);
      if (pair.length !== 2 || first === undefined || last === undefined)
        errors.pools ??=
          "開始と終了を省略せず、IPv4 アドレスで入力してください。";
      else if (first > last)
        errors.pools ??= "終了 IP は開始 IP 以上にしてください。";
      else if (!usable(first) || !usable(last))
        errors.pools ??=
          candidate.subnet + " 内のホスト IP を指定してください。";
      else {
        const interval = { first, last };
        const shared = dynamicRange && overlap(interval, dynamicRange);
        total += last - first + 1;
        if (shared) {
          errors.pools ??=
            shared +
            " が Docker 動的範囲と重複しています。" +
            (auto ? "" : "固定 IP 範囲を変更してください。");
          if (auto)
            errors.dynamic ??= shared + " が固定 IP 範囲と重複しています。";
        } else if (protectedIn(interval))
          errors.pools ??= "Bridge IP または上流 Gateway と重複しています。";
        else if (fixed.some((r) => overlap(interval, r)))
          errors.pools ??= "固定 IP 範囲同士が重複しています。";
        else if (total > 4096)
          errors.pools ??= "固定 IP は合計 4096 件までです。";
        fixed.push(interval);
      }
    }

  const excludedList: number[] = [];
  if (exclude.length > 4096 || new Set(exclude).size !== exclude.length)
    errors.exclude = "除外 IP は重複なく 4096 件以内で指定してください。";
  if (exclude.length <= 4096) {
    let skipped = 0;
    for (const value of exclude) {
      const ip = ipv4(value);
      if (ip === undefined || !usable(ip)) {
        errors.exclude ??=
          candidate.subnet +
          " 内のホスト IP をカンマ区切りで入力してください。";
        continue;
      }
      excludedList.push(ip);
      if (
        auto &&
        dynamicRange &&
        dynamicRange.first <= ip &&
        ip <= dynamicRange.last
      )
        errors.exclude ??= value + " が Docker 動的範囲と重複しています。";
      if (fixed.some((r) => r.first <= ip && ip <= r.last)) skipped++;
    }
    if (!errors.pools && !errors.exclude && total && skipped === total)
      errors.exclude = "固定 IP がすべて除外されています。";
  }
  const protectedList = protectedIPs.filter(
    (ip): ip is number => ip !== undefined && !!usable(ip),
  );
  const preview =
    subnet &&
    allocation(subnet, dynamicRange, fixed, protectedList, excludedList, auto);
  return { pools, exclude, errors, preview };
}

export type Usage =
  | "dynamic"
  | "fixed"
  | "excluded"
  | "protected"
  | "conflict"
  | "reserved"
  | "unused";
type Span = Interval & { usage: Usage };

// Split only at range boundaries, even on subnets with millions of addresses.
function allocation(
  subnet: Interval,
  dynamic: Interval | undefined,
  fixed: Interval[],
  protectedIPs: number[],
  excluded: number[],
  auto: boolean,
) {
  const cuts = new Set([subnet.first, subnet.last + 1]);
  const skip = new Set(excluded);
  const changes = new Map<number, number>();
  for (const ip of [subnet.first, subnet.last, ...protectedIPs, ...skip]) {
    cuts.add(ip);
    cuts.add(ip + 1);
  }
  if (dynamic) {
    cuts.add(dynamic.first);
    cuts.add(dynamic.last + 1);
  }
  for (const r of fixed) {
    cuts.add(r.first);
    cuts.add(r.last + 1);
    changes.set(r.first, (changes.get(r.first) ?? 0) + 1);
    changes.set(r.last + 1, (changes.get(r.last + 1) ?? 0) - 1);
  }
  function classify(ip: number, depth: number): Usage {
    const docker = dynamic && ip >= dynamic.first && ip <= dynamic.last;
    const guarded = protectedIPs.includes(ip);
    if (
      depth > 1 ||
      (docker && (depth || (auto && skip.has(ip)))) ||
      (guarded && (docker || depth))
    )
      return "conflict";
    if (ip === subnet.first || ip === subnet.last) return "reserved";
    if (guarded) return "protected";
    if (docker) return "dynamic";
    if (skip.has(ip)) return "excluded";
    return depth ? "fixed" : "unused";
  }
  const points = [...cuts].sort((a, b) => a - b);
  const spans: Span[] = [];
  const counts: Record<Usage, number> = {
    dynamic: 0,
    fixed: 0,
    excluded: 0,
    protected: 0,
    conflict: 0,
    reserved: 0,
    unused: 0,
  };
  let depth = 0;
  for (let i = 0; i < points.length - 1; i++) {
    const first = points[i],
      last = points[i + 1] - 1;
    depth += changes.get(first) ?? 0;
    const usage = classify(first, depth);
    counts[usage] += last - first + 1;
    const previous = spans.at(-1);
    if (previous?.usage === usage) previous.last = last;
    else spans.push({ first, last, usage });
  }
  return {
    subnet,
    spans,
    counts,
    conflict: spans.find((s) => s.usage === "conflict")?.first,
    start: fixed[0]?.first ?? dynamic?.first ?? excluded[0] ?? subnet.first,
  };
}

export function cidrBound(cidr: string, strict = false): [bigint, bigint, number] | null {
  if (strict && !/^[a-fA-F0-9.:]+\/[0-9]{1,3}$/.test(cidr)) return null;
  const [address, length] = cidr.split("/");
  const v6 = address.includes(":"),
    bits = v6 ? 128 : 32,
    prefix = Number(length);
  if (!length || !Number.isInteger(prefix) || prefix < 0 || prefix > bits)
    return null;
  try {
    let n = 0n;
    if (v6) {
      const halves = address.split("::");
      if (strict && halves.length > 2) return null;
      const left = halves[0] ? halves[0].split(":") : [],
        right = halves[1] ? halves[1].split(":") : [];
      if (strict && halves.length === 2 && left.length + right.length >= 8) return null;
      const parts =
        halves.length === 2
          ? [
              ...left,
              ...Array(8 - left.length - right.length).fill("0"),
              ...right,
            ]
          : left;
      if (parts.length !== 8) return null;
      for (const part of parts) {
        if (!/^[0-9a-f]{1,4}$/i.test(part)) return null;
        n = (n << 16n) + BigInt(`0x${part}`);
      }
    } else {
      if (strict && ipv4(address) === undefined) return null;
      const parts = address.split(".");
      if (parts.length !== 4) return null;
      for (const part of parts) {
        if (!/^\d+$/.test(part) || Number(part) > 255) return null;
        n = (n << 8n) + BigInt(part);
      }
    }
    const size = 1n << BigInt(bits - prefix),
      start = (n / size) * size;
    if (strict && (n !== start || !prefix)) return null;
    return [start, start + size - 1n, bits];
  } catch {
    return null;
  }
}
