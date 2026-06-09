#!/bin/bash
USPKEY="/etc/prod2026.key"
OUTPUT_FOLDER="/home/admin/www/medias/test_package_meteo"
if [ ! -d "$OUTPUT_FOLDER" ]; then
  mkdir "$OUTPUT_FOLDER"
fi

#packaging video
echo "packaging video"
echo "####################"
mp4split --license-key=$USPKEY --brand=piff --brand=iso9 -o "$OUTPUT_FOLDER/meteo_216.ismv"  meteo_216.mp4 --track_id=1 --track_type=video 
mp4split --license-key=$USPKEY --brand=piff --brand=iso9 -o "$OUTPUT_FOLDER/meteo_360.ismv"  meteo_360.mp4 --track_id=1 --track_type=video 
mp4split --license-key=$USPKEY --brand=piff --brand=iso9 -o "$OUTPUT_FOLDER/meteo_540.ismv"  meteo_540.mp4 --track_id=1 --track_type=video 
mp4split --license-key=$USPKEY --brand=piff --brand=iso9 -o "$OUTPUT_FOLDER/meteo_720.ismv"  meteo_720.mp4 --track_id=1 --track_type=video 
mp4split --license-key=$USPKEY --brand=piff --brand=iso9 -o "$OUTPUT_FOLDER/meteo_1080.ismv" meteo_1080.mp4 --track_id=1 --track_type=video 

#packaging audio
echo "packaging audio"
echo "####################"
mp4split --license-key=$USPKEY -o "$OUTPUT_FOLDER/meteo_audio_fra.isma" meteo_audio_fre.mp4 --track_id=1 --track_type=audio
mp4split --license-key=$USPKEY -o "$OUTPUT_FOLDER/meteo_audio_qaa.isma" meteo_audio_qaa.mp4 --track_id=1 --track_type=audio
mp4split --license-key=$USPKEY -o "$OUTPUT_FOLDER/meteo_audio_qad.isma" meteo_audio_qad.mp4 --track_id=1 --track_type=audio

#fabrication ism
echo "creation ism video"
echo "####################"
mp4split --license-key=$USPKEY \
--hds.disable --iss.disable \
--hls.minimum_fragment_length=8 \
--start_segments_with_iframe \
--hls.client_manifest_version=5 \
--hls.no_multiplex \
--hls.no_audio_only \
--hls.no_discontinuities \
--hls.subtitles_subformat=WebVTT \
--hls.key=:a52a3a5fb9e8039de7a8671d5b8056ae \
--hls.license_server_url=https://cloudreplay.ftven.fr/keys/a52a.key \
--mpd.playout=clear \
--mpd.min_buffer_time=20 \
-o "$OUTPUT_FOLDER/meteo.ism" \
"$OUTPUT_FOLDER/meteo_audio_fra.isma" --track_id=1 --track_type=audio --track_language=fre  --track_role=main --track_bitrate=96000 \
"$OUTPUT_FOLDER/meteo_audio_qaa.isma" --track_id=1 --track_type=audio --track_language=qaa  --track_role=alternate --track_bitrate=96000 \
"$OUTPUT_FOLDER/meteo_audio_qad.isma" --track_id=1 --track_type=audio --track_language=qad  --track_role=alternate --track_bitrate=96000 \
"$OUTPUT_FOLDER/meteo_216.ismv"  --track_id=1 --track_type=video --track_bitrate=400000 \
"$OUTPUT_FOLDER/meteo_360.ismv"  --track_id=1 --track_type=video --track_bitrate=950000 \
"$OUTPUT_FOLDER/meteo_540.ismv"  --track_id=1 --track_type=video --track_bitrate=1400000 \
"$OUTPUT_FOLDER/meteo_720.ismv"  --track_id=1 --track_type=video --track_bitrate=2000000 \
"$OUTPUT_FOLDER/meteo_1080.ismv" --track_id=1 --track_type=video --track_bitrate=5000000 
