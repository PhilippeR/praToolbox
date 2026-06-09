#!/bin/bash
USPKEY="/etc/prod2026.key"
OUTPUT_FOLDER="/home/admin/www/medias/test_package_annika"
if [ ! -d "$OUTPUT_FOLDER" ]; then
  mkdir "$OUTPUT_FOLDER"
fi

#packaging video
echo "packaging video"
echo "####################"
mp4split --license-key=$USPKEY --brand=piff --brand=iso9 -o "$OUTPUT_FOLDER/annika_216.ismv"  annika_216.mp4 --track_id=1 --track_type=video 
mp4split --license-key=$USPKEY --brand=piff --brand=iso9 -o "$OUTPUT_FOLDER/annika_360.ismv"  annika_360.mp4 --track_id=1 --track_type=video 
mp4split --license-key=$USPKEY --brand=piff --brand=iso9 -o "$OUTPUT_FOLDER/annika_540.ismv"  annika_540.mp4 --track_id=1 --track_type=video 
mp4split --license-key=$USPKEY --brand=piff --brand=iso9 -o "$OUTPUT_FOLDER/annika_720.ismv"  annika_720.mp4 --track_id=1 --track_type=video 
mp4split --license-key=$USPKEY --brand=piff --brand=iso9 -o "$OUTPUT_FOLDER/annika_1080.ismv" annika_1080.mp4 --track_id=1 --track_type=video 

#packaging audio
echo "packaging audio"
echo "####################"
mp4split --license-key=$USPKEY -o "$OUTPUT_FOLDER/annika_audio_fra.isma" annika_audio_fra.mp4 --track_id=1 --track_type=audio
mp4split --license-key=$USPKEY -o "$OUTPUT_FOLDER/annika_audio_qaa.isma" annika_audio_qaa.mp4 --track_id=1 --track_type=audio

#packaging sous titre 
echo "packaging  sous titre"
echo "####################"
mp4split --license-key=$USPKEY -o "$OUTPUT_FOLDER/annika_ss.ismt" --fragment_duration=10000 SS019TVL-S02-CDESG-ANNIKA-2.vtt 
mp4split --license-key=$USPKEY -o "$OUTPUT_FOLDER/annika_sf.ismt" --fragment_duration=10000 SF019TVL-S02-CDESG-ANNIKA-2.vtt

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
-o "$OUTPUT_FOLDER/annika.ism" \
"$OUTPUT_FOLDER/annika_audio_fra.isma" --track_id=1 --track_type=audio --track_language=fre  --track_role=main --track_bitrate=96000 \
"$OUTPUT_FOLDER/annika_audio_qaa.isma" --track_id=1 --track_type=audio --track_language=qaa  --track_role=alternate --track_bitrate=96000 \
"$OUTPUT_FOLDER/annika_sf.ismt"   --track_type=text --track_language=fre --track_description="Sous-Titres Français" --track_role=subtitle --track_bitrate=1000 \
"$OUTPUT_FOLDER/annika_ss.ismt"   --track_type=text --track_language=qsm --track_description="Sous-Titres Malentendant" --track_role=subtitle --track_bitrate=1000 \
"$OUTPUT_FOLDER/annika_216.ismv"  --track_id=1 --track_type=video --track_bitrate=400000 \
"$OUTPUT_FOLDER/annika_360.ismv"  --track_id=1 --track_type=video --track_bitrate=950000 \
"$OUTPUT_FOLDER/annika_540.ismv"  --track_id=1 --track_type=video --track_bitrate=1400000 \
"$OUTPUT_FOLDER/annika_720.ismv"  --track_id=1 --track_type=video --track_bitrate=2000000 \
"$OUTPUT_FOLDER/annika_1080.ismv" --track_id=1 --track_type=video --track_bitrate=5000000 
