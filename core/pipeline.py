import os
import sys
import subprocess
import imageio_ffmpeg
from core.logger import LiveDebugger

creation_flags = 0
if sys.platform == "win32":
    creation_flags = subprocess.CREATE_NO_WINDOW
from core.audio import process_audio_file
from core.image_processor import process_image_file
from core.video_processor import process_video_file
from core.metadata_prober import is_image_filename
from core.tempdir import get_temp_file_path

@LiveDebugger.trace(module_name="PIPELINE")
def process_media(input_path, output_path, options, progress_dict, task_id):
    is_cancelled_cb = options.get('is_cancelled')
    if is_cancelled_cb and is_cancelled_cb():
        raise RuntimeError("Processing cancelled by user")

    proc_aud = options.get('process_audio')
    reverse = options.get('reverse')
    carrier_freq = options.get('carrier_freq', 8000)
    
    is_image = is_image_filename(input_path)
    is_audio = input_path.lower().endswith(('.mp3', '.wav', '.flac', '.ogg', '.m4a'))

    try:
        # IMAGE PIPELINE
        if is_image:
            LiveDebugger.log("ROUTE", f"Routing '{os.path.basename(input_path)}' to IMAGE processing pipeline", level="INFO", module="PIPELINE")
            process_image_file(input_path, output_path, options, progress_dict, task_id)
            return

        # AUDIO ONLY PIPELINE
        if is_audio:
            LiveDebugger.log("ROUTE", f"Routing '{os.path.basename(input_path)}' to AUDIO processing pipeline", level="INFO", module="PIPELINE")
            ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
            temp_wav = get_temp_file_path(os.path.basename(input_path) + "_temp.wav")
            LiveDebugger.log("AUDIO_DECODE", f"Converting audio input to temp WAV -> {temp_wav}", level="DEBUG", module="PIPELINE")
            subprocess.run([ffmpeg_exe, '-y', '-i', input_path, temp_wav], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creation_flags)
            
            if is_cancelled_cb and is_cancelled_cb():
                if os.path.exists(temp_wav): os.remove(temp_wav)
                raise RuntimeError("Processing cancelled by user")

            if proc_aud: 
                LiveDebugger.log("AUDIO_SCRAMBLE", f"Processing audio track | decrypt={reverse}, method={options.get('aud_method', 'inversion')}", level="DEBUG", module="PIPELINE")
                process_audio_file(
                    temp_wav, temp_wav, is_decrypt=reverse,
                    method=options.get('aud_method', 'inversion'),
                    key=options.get('aud_key', 42),
                    num_splits=options.get('aud_splits', 10),
                    carrier_freq=carrier_freq,
                    vol_factor=options.get('vol_factor', 1.0),
                    aud_track=options.get('aud_track', 'both'),
                    patch_intervals=options.get('patch_intervals')
                )
            progress_dict[task_id] = 50
            
            if is_cancelled_cb and is_cancelled_cb():
                if os.path.exists(temp_wav): os.remove(temp_wav)
                raise RuntimeError("Processing cancelled by user")

            # Resolve codec + best bitrate against the output container so an
            # incompatible pair (e.g. AAC in .ogg) never writes a 0-byte file.
            from core.metadata_prober import (
                probe_media_file, resolve_audio_output_codec, sanitize_audio_sr,
            )
            out_ext = os.path.splitext(output_path)[1].lower()
            # Use the source channel count: process_audio_file upmixes mono to
            # stereo in temp_wav, so probing the WAV would hide mono limits.
            src_info = probe_media_file(input_path)
            target_codec, aud_b = resolve_audio_output_codec(
                out_ext, options.get('aud_codec', 'aac'),
                options.get('aud_bitrate', 'auto'),
                channels=src_info.get('audio_channels'),
            )
            codec_args = ['-c:a', target_codec]
            if aud_b:
                codec_args.extend(['-b:a', aud_b])
            aud_sr = sanitize_audio_sr(options.get('aud_sr', '48000'), target_codec)

            LiveDebugger.log("AUDIO_ENCODE", f"Encoding final audio output -> '{output_path}' with args: {codec_args} -ar {aud_sr}", level="DEBUG", module="PIPELINE")
            enc = subprocess.run(
                [ffmpeg_exe, '-y', '-i', temp_wav] + codec_args + ['-ar', aud_sr, output_path],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                encoding='utf-8', errors='ignore', creationflags=creation_flags,
            )
            if os.path.exists(temp_wav):
                os.remove(temp_wav)
            if enc.returncode != 0 or not os.path.exists(output_path) or os.path.getsize(output_path) == 0:
                raise RuntimeError(
                    f"Audio encoding failed ({target_codec} -> {out_ext}): {enc.stderr.strip()[-600:]}"
                )
            progress_dict[task_id] = 100
            LiveDebugger.log("COMPLETE", f"Audio processing finished successfully: '{output_path}'", level="INFO", module="PIPELINE")
            return

        # VIDEO PIPELINE
        LiveDebugger.log("ROUTE", f"Routing '{os.path.basename(input_path)}' to VIDEO processing pipeline", level="INFO", module="PIPELINE")
        process_video_file(input_path, output_path, options, progress_dict, task_id)
    except Exception as e:
        # Delete corrupted / partial output if cancelled or aborted
        if os.path.exists(output_path):
            try:
                os.remove(output_path)
            except Exception:
                pass
        raise