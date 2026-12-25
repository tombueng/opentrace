// Host test: renders every mode with render.h and writes <outdir>/<mode>.bin (interleaved, 2 bytes per sample).
// build: g++ -O2 -std=c++17 -o host_render host_render.cpp
#include "../render.h"
#include <vector>
int main(int argc, char **argv) {
  const char *out = argc > 1 ? argv[1] : ".";
  for (int i = 0; i < NMODES; i++) {
    const ModeDef &m = MODES[i];
    std::vector<uint8_t> d(2 * m.S);
    bool ok = render_mode(m, d.data(), 0, 0, 0);
    printf("%-12s f=%u S=%u period=%.2f ms %s\n", m.name, m.f, m.S, 1000.0 * m.S / m.f, ok ? "ok" : "OVERFLOW");
    char p[256];
    snprintf(p, sizeof p, "%s/%s.bin", out, m.name);
    FILE *f = fopen(p, "wb");
    fwrite(d.data(), 1, d.size(), f);
    fclose(f);
  }
}
