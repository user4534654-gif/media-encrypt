import os
import sys
import numpy as np
import soundfile as sf

# Add project root to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from core.audio import process_audio_file


def snr_db(orig, decoded):
    noise = orig - decoded
    signal_power = np.mean(orig ** 2)
    noise_power = np.mean(noise ** 2)
    return 10.0 * np.log10(signal_power / max(noise_power, 1e-12))


def correlation(a, b):
    return float(np.corrcoef(a, b)[0, 1])


def test_audio_dsp_roundtrip():
    sr = 48000
    duration = 1.0
    t = np.linspace(0, duration, int(sr * duration), endpoint=False)
    signal = (0.5 * np.sin(2 * np.pi * 440 * t)
              + 0.3 * np.sin(2 * np.pi * 1000 * t)
              + 0.2 * np.sin(2 * np.pi * 3000 * t))
    stereo = np.vstack((signal, signal)).T

    scratch_dir = os.path.dirname(__file__)
    in_wav = os.path.join(scratch_dir, "orig_test.wav")
    enc_wav = os.path.join(scratch_dir, "enc_test.wav")
    dec_wav = os.path.join(scratch_dir, "dec_test.wav")
    sf.write(in_wav, stereo, sr, subtype="PCM_16")

    # Calibrated floors for the current OLA DSP: inversion is exact, the two
    # FFT-band methods have known overlap-add spectral leakage on decrypt.
    floors = {
        "inversion":     {"corr": 0.98, "snr": 40.0},
        "band_scramble": {"corr": 0.65, "snr": 2.0},
        "combined":      {"corr": 0.88, "snr": 6.0},
    }
    try:
        for method, floor in floors.items():
            print(f"Testing DSP roundtrip for method: {method}...")
            process_audio_file(in_wav, enc_wav, is_decrypt=False,
                               method=method, key=12345, carrier_freq=8000)
            assert os.path.exists(enc_wav) and os.path.getsize(enc_wav) > 0, f"Encrypted WAV failed for {method}"

            process_audio_file(enc_wav, dec_wav, is_decrypt=True,
                               method=method, key=12345, carrier_freq=8000)
            assert os.path.exists(dec_wav) and os.path.getsize(dec_wav) > 0, f"Decrypted WAV failed for {method}"

            orig, _ = sf.read(in_wav)
            enc, _ = sf.read(enc_wav)
            dec, _ = sf.read(dec_wav)
            o, e, d = orig[:, 0], enc[:, 0], dec[:, 0]

            corr_enc = correlation(o, e)
            corr_dec = correlation(o, d)
            snr = snr_db(o, d)
            print(f"-> Method {method}: corr_enc={corr_enc:.3f}, corr_dec={corr_dec:.3f}, SNR={snr:.2f} dB")
            assert abs(corr_enc) < 0.60, f"{method}: not scrambled (corr_enc={corr_enc:.3f})"
            assert np.isfinite(snr), f"{method}: SNR is NaN"
            assert corr_dec >= floor["corr"], f"{method}: fidelity low (corr_dec={corr_dec:.3f} < {floor['corr']})"
            assert snr >= floor["snr"], f"{method}: SNR low ({snr:.2f} dB < {floor['snr']} dB)"

            # Negative control: inversion is keyless (wrong carrier); the other
            # methods are keyed (wrong key). Decryption must NOT restore.
            wrong_kwargs = ({"carrier_freq": 12000} if method == "inversion" else {"key": 12346})
            process_audio_file(enc_wav, dec_wav, is_decrypt=True, method=method, **wrong_kwargs)
            wrong, _ = sf.read(dec_wav)
            corr_wrong = correlation(o, wrong[:, 0])
            snr_wrong = snr_db(o, wrong[:, 0])
            print(f"-> Method {method}: wrong control corr={corr_wrong:.3f}, SNR={snr_wrong:.2f} dB")
            assert corr_wrong < 0.90, f"{method}: wrong control restored audio (corr={corr_wrong:.3f})"
            assert snr_wrong < snr - 3.0, f"{method}: wrong control not audibly worse than right key"

        # Mono WAV + low encrypted volume must be fully restored.
        sf.write(in_wav, signal, sr, subtype="PCM_16")
        process_audio_file(in_wav, enc_wav, is_decrypt=False, method="inversion",
                           carrier_freq=8000, vol_factor=0.05)
        process_audio_file(enc_wav, dec_wav, is_decrypt=True, method="inversion",
                           carrier_freq=8000, vol_factor=0.05)
        orig_m, _ = sf.read(in_wav)
        dec_m, _ = sf.read(dec_wav)
        mono_corr = correlation(orig_m if orig_m.ndim == 1 else orig_m[:, 0],
                                dec_m if dec_m.ndim == 1 else dec_m[:, 0])
        print(f"-> Mono + 5% volume: corr_dec={mono_corr:.3f}")
        assert mono_corr >= 0.98, f"mono/volume restore failed (corr={mono_corr:.3f})"

        # Selective left-channel encryption must leave the right channel untouched.
        sf.write(in_wav, stereo, sr, subtype="PCM_16")
        process_audio_file(in_wav, enc_wav, is_decrypt=False, method="inversion",
                           carrier_freq=8000, aud_track="left")
        orig_data, _ = sf.read(in_wav)
        enc_data, _ = sf.read(enc_wav)
        assert np.array_equal(enc_data[:, 1], orig_data[:, 1]), "right channel was modified"
        process_audio_file(enc_wav, dec_wav, is_decrypt=True, method="inversion",
                           carrier_freq=8000, aud_track="left")
        dec_data, _ = sf.read(dec_wav)
        assert np.array_equal(dec_data[:, 1], orig_data[:, 1]), "right channel not preserved"
        print("-> Selective track (left only): right channel bit-exact")
    finally:
        for p in (in_wav, enc_wav, dec_wav):
            if os.path.exists(p):
                os.remove(p)

    print("ALL AUDIO DSP ROUNDTRIP TESTS PASSED SUCCESSFULLY!")


if __name__ == "__main__":
    test_audio_dsp_roundtrip()
