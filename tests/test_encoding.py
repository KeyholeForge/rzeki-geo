from rzeki_geo import encoding as enc


def test_line_roundtrip_and_size():
    pts = [(21.012345, 52.23456), (21.012355, 52.23466), (21.1, 52.0)]
    blob = enc.encode_line(pts)
    assert len(blob) == 8 * 3
    out = enc.decode_line(blob)
    for (a, b), (c, d) in zip(pts, out):
        assert abs(a - c) <= 0.51e-5 and abs(b - d) <= 0.51e-5


def test_line_delta_layout():
    blob = enc.encode_line([(1.0, 2.0), (1.00001, 1.99999)])
    import struct
    assert struct.unpack("<4i", blob) == (100000, 200000, 1, -1)


def test_duplicate_points_dropped():
    assert len(enc.encode_line([(1.0, 2.0), (1.000001, 2.000001), (1.1, 2.0)])) == 16


def test_polygon_roundtrip():
    outer = [(0, 0), (1, 0), (1, 1), (0, 1), (0, 0)]
    hole = [(0.2, 0.2), (0.4, 0.2), (0.4, 0.4), (0.2, 0.2)]
    rings = enc.decode_polygon(enc.encode_polygon([outer, hole]))
    assert len(rings) == 2
    assert rings[0] == [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    assert len(rings[1]) == 3


def test_polyline_google_example():
    # przykład z dokumentacji Google: (38.5,-120.2), (40.7,-120.95), (43.252,-126.453)
    lats = [3850000, 4070000, 4325200]
    lons = [-12020000, -12095000, -12645300]
    s = enc.encode_polyline((lons, lats))
    assert s == "_p~iF~ps|U_ulLnnqC_mqNvxq`@"
    back = enc.decode_polyline(s)
    assert back[0] == (-120.2, 38.5)
