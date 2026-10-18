# Upstream tools

This is an integration repository, not a fork or a claim to have created its dependencies.

- FFmpeg: https://github.com/FFmpeg/FFmpeg — headless media analysis and rendering. The installed ImageIO FFmpeg binary's licenses must be reviewed before redistributing that binary.
- MoviePy: https://github.com/Zulko/moviepy — Python media inspection; MIT licensed. The pipeline uses the version 2 API.
- ImageIO FFmpeg: https://github.com/imageio/imageio-ffmpeg — runtime binary discovery; installed through the pinned package.
- Pillow and NumPy — timestamped contact sheets and image sampling.

Remotion and OpenFilm were assessed but are not required for this release. This pipeline prioritizes unattended execution and existing footage, with a schema-validated edit plan rather than generated executable code.

Provider compatibility is established by live checks, not by a repository description. A passing synthetic render test does not prove a live provider, Telegram, or cloud deployment.
