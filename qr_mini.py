#!/usr/bin/env python3
"""零外部依赖纯 Python QR Code 编码器（支持 Version 2/3, ECC-L, Byte Mode，最多 53 字节）。
专为 Cardputer Zero 局域网配对短网址设计，无需安装任何第三方库。
"""

# GF(256) 指数/对数表（本原多项式 x^8 + x^4 + x^3 + x^2 + 1 = 0x11D）
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    return 0 if (a == 0 or b == 0) else _EXP[_LOG[a] + _LOG[b]]


def _rs_gen_poly(nsym: int) -> list:
    poly = [1]
    for i in range(nsym):
        nxt = [0] * (len(poly) + 1)
        f = _EXP[i]
        for j, c in enumerate(poly):
            nxt[j] ^= c
            nxt[j + 1] ^= _gf_mul(c, f)
        poly = nxt
    return poly


def _rs_encode(data: list, nsym: int) -> list:
    gen = _rs_gen_poly(nsym)
    res = list(data) + [0] * nsym
    for i in range(len(data)):
        coef = res[i]
        if coef != 0:
            for j in range(1, len(gen)):
                res[i + j] ^= _gf_mul(gen[j], coef)
    return res[len(data):]


# Version 参数 (ECC-L, 单块): (size, data_codewords, ec_codewords, align_coords)
_VERSIONS = {
    2: (25, 34, 10, [6, 18]),
    3: (29, 55, 15, [6, 22]),
}

# Format Info (ECC-L = 01, mask 0..7) 预计算 15-bit 掩码后值（标准 ISO/IEC 18004）
_FORMAT_L = [
    0x77C4, 0x72F3, 0x7DAA, 0x789D,
    0x662F, 0x6318, 0x6C41, 0x6976,
]


def _build_codewords(text: str):
    raw = text.encode("utf-8")
    if len(raw) > 53:
        raise ValueError(f"QR payload too long ({len(raw)} bytes > 53 bytes limit)")
    ver = 2 if len(raw) <= 32 else 3
    size, data_cw, ec_cw, aligns = _VERSIONS[ver]

    bits = []
    def push(val, nbits):
        for k in range(nbits - 1, -1, -1):
            bits.append((val >> k) & 1)

    push(0b0100, 4)        # Byte mode
    push(len(raw), 8)      # Char count
    for b in raw:
        push(b, 8)
    # Terminator (最多 4 个 0)
    rem = data_cw * 8 - len(bits)
    push(0, min(4, rem))
    # Byte 对齐
    while len(bits) % 8 != 0:
        bits.append(0)
    # 转为字节并补齐 0xEC / 0x11
    cw = []
    for i in range(0, len(bits), 8):
        v = 0
        for b in bits[i:i + 8]:
            v = (v << 1) | b
        cw.append(v)
    pad = [0xEC, 0x11]
    idx = 0
    while len(cw) < data_cw:
        cw.append(pad[idx % 2])
        idx += 1

    ec = _rs_encode(cw, ec_cw)
    return ver, size, aligns, cw + ec


def _place_patterns(size: int, aligns: list):
    mat = [[None] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def set_f(r, c, v):
        if 0 <= r < size and 0 <= c < size:
            mat[r][c] = v
            func[r][c] = True

    def finder(r0, c0):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = (0 <= dr <= 6 and 0 <= dc <= 6)
                    in_border = (dr in (0, 6) or dc in (0, 6))
                    in_center = (2 <= dr <= 4 and 2 <= dc <= 4)
                    set_f(r, c, 1 if (in_outer and (in_border or in_center)) else 0)

    finder(0, 0)
    finder(0, size - 7)
    finder(size - 7, 0)

    # Alignment pattern (Version 2/3 只有一个右下角对齐图案)
    ar, ac = aligns[-1], aligns[-1]
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            v = 1 if (max(abs(dr), abs(dc)) in (0, 2)) else 0
            set_f(ar + dr, ac + dc, v)

    # Timing patterns
    for i in range(8, size - 8):
        v = 1 if (i % 2 == 0) else 0
        set_f(6, i, v)
        set_f(i, 6, v)

    # Dark module & reserve format areas
    set_f(size - 8, 8, 1)
    for i in range(9):
        if i != 6:
            if not func[8][i]: set_f(8, i, 0)
            if not func[i][8]: set_f(i, 8, 0)
    for i in range(8):
        if not func[8][size - 1 - i]: set_f(8, size - 1 - i, 0)
        if not func[size - 1 - i][8]: set_f(size - 1 - i, 8, 0)
    return mat, func


def _apply_format(mat: list, size: int, mask_id: int):
    fmt = _FORMAT_L[mask_id]
    bits = [(fmt >> i) & 1 for i in range(15)]  # LSB first
    # 沿左上 Finder 周围
    coords1 = [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
               (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)]
    # 沿左下与右上 Finder
    coords2 = [(size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
               (size - 5, 8), (size - 6, 8), (size - 7, 8),
               (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
               (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1)]
    for i in range(15):
        r1, c1 = coords1[i]
        r2, c2 = coords2[i]
        mat[r1][c1] = bits[14 - i]
        mat[r2][c2] = bits[14 - i]


def encode_qr(text: str) -> list:
    """返回二维 0/1 矩阵（1=黑，0=白）。"""
    _, size, aligns, all_cw = _build_codewords(text)
    mat, func = _place_patterns(size, aligns)

    # 展开所有数据+纠错位（MSB first）
    bits = []
    for b in all_cw:
        for k in range(7, -1, -1):
            bits.append((b >> k) & 1)

    # 按蛇形从右下往左填数据位，应用 Mask 0: (r + c) % 2 == 0
    mask_id = 0
    bi = 0
    col = size - 1
    up = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if up else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not func[r][c]:
                    v = bits[bi] if bi < len(bits) else 0
                    bi += 1
                    if (r + c) % 2 == 0:
                        v ^= 1
                    mat[r][c] = v
        up = not up
        col -= 2

    _apply_format(mat, size, mask_id)
    return mat
