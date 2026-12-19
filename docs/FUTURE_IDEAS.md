# Future Architecture Ideas

## Bitstream-Level Encryption (No OpenCV Frame Decoding/Re-encoding)

Currently, video encryption decodes every frame to raw BGR pixels via OpenCV/PyAV, permutes pixel tiles, and re-encodes the resulting "scrambled" frame with FFmpeg (`libx264`, `libx265`, `libvpx-vp9`, `libaom-av1`). Because block shuffling destroys spatial and temporal correlation, standard encoders lose quality at tile seams and spend extra bitrate on artificial edges.

### Alternative: Codec-Domain / Bitstream Scrambling
Instead of permuting raw pixels before compression, encrypt or permute elements **inside the already-compressed video bitstream** (after a normal, unscrambled encode):

1. **Zero Generation / Zero Seams Loss:** The encoder compresses the original coherent video normally (skin next to skin, clothes next to clothes, smooth motion vectors), so compression efficiency and visual quality remain 100% intact.
2. **Format-Preserving Scrambling Targets (H.264 / H.265 / AV1):**
   - **Macroblock / CTU / Tile permutation** at the bitstream syntax level (where independent slices/tiles exist).
   - **Intra-prediction mode & Motion Vector (MV) difference encryption** (encrypting sign bits or MVD residuals).
   - **DCT / Transform coefficient sign & suffix encryption** (CABAC/CAVLC bypass bins, keeping bitstream length and decoder compliance intact).
3. **Trade-offs to Keep in Mind:**
   - Codec-specific parsers and bit-level writers are required per standard (H.264 CABAC, H.265 HEVC, AV1).
   - Incompatible with arbitrary pixel-domain editing/filtering on the encrypted video (re-encoding an encrypted bitstream destroys the cipher).
   - Best suited as an optional "Lossless-Quality / Bitstream Mode" alongside the current pixel-domain pipeline.
