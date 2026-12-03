specVersion: 1
description: >-
  Client Gateway HTTP listener, Atlas discovery, Link registration, media
  supervisor and controller limits. See README.md and DESIGN.md.
properties:
  host:
    type: string
    description: HTTP bind address. Use 0.0.0.0 for client access over the robot LAN.
  port: {type: integer}
  link_ttl_s: {type: number}
  owner_tokens: {type: object}
  allowed_upstreams: {type: array}
  fixed_links:
    type: array
    description: >-
      HTTP direct_url is derived from upstream_url; loopback and wildcard
      hosts use the hostname used to access Gateway. Set direct_url explicitly
      for different exposed ports or hostnames, and direct_ready to true when
      the page supports the Panel readiness handshake.
  field_display:
    type: object
    description: >-
      Optional field labels, units, and chart hints keyed by contract ID, then
      by published message field path.
  read_only_contracts:
    type: array
    description: Explicitly verified read-only RPC and server-stream contract IDs.
  command_timeout_s:
    type: number
    default: 0.5
    minimum: 0.2
    maximum: 2.0
    description: Stop continuous movement after this many seconds without a command from its owner.
  controllers:
    type: object
    description: >-
      Optional velocity limits for ROS 2 twist_in controllers, keyed by provider
      id, for example tiago_chassis: {linear_x_max_mps: 0.15, angular_z_max_rad_s: 0.4}.
      Deployments set this in the client_gateway service config. A controller
      without an entry falls back to 0.25 m/s and 0.5 rad/s. Set
      linear_y_max_mps for a chassis that supports lateral motion; it defaults to zero.
  discovery_interval_s: {type: number}
  discovery_timeout_s: {type: number}
  query_timeout_s: {type: number}
  action_timeout_s: {type: number}
  max_active_executions:
    type: integer
    default: 16
    minimum: 1
    maximum: 128
    description: >-
      Maximum number of active or unconfirmed bounded moves.
  sample_ttl_s: {type: number}
  source_idle_ttl_s:
    type: number
    default: 15
    description: Close an opened source after this many seconds without readers.
  camera_fps:
    type: number
    description: >-
      Default MJPEG stream frame rate when the client omits ?fps=. Requests may
      ask for more, up to camera_fps_max.
  camera_fps_max:
    type: number
    description: >-
      Upper bound for per-stream ?fps= requests. Incoming RGB samples are
      accepted at this rate so any stream may reach it.
  camera_quality:
    type: integer
    description: >-
      Default JPEG quality (1-100) for RGB streams and snapshots when the
      client omits ?quality=.
  camera_quality_max:
    type: integer
    description: Upper bound for per-stream ?quality= requests.
  max_streams: {type: integer}
  move_step_m: {type: number}
  turn_step_deg: {type: number}
  media_enabled:
    type: boolean
    default: false
    description: >-
      Start MediaMTX and the FFmpeg publishers for RTSP Links. rbnx sets this to
      true when the deployment declares a video Link.
  mediamtx_binary: {type: string, default: mediamtx}
  ffmpeg_binary: {type: string, default: ffmpeg}
  media_bind_host:
    type: string
    default: 127.0.0.1
    description: Address MediaMTX binds its RTSP listener to; the other listeners stay on loopback.
  media_rtsp_port: {type: integer, default: 8554, minimum: 1, maximum: 65535}
  media_rtp_port: {type: integer, default: 8000, minimum: 1, maximum: 65535}
  media_rtcp_port: {type: integer, default: 8001, minimum: 1, maximum: 65535}
  media_rtmp_port: {type: integer, default: 1935, minimum: 1, maximum: 65535}
  media_hls_port: {type: integer, default: 8888, minimum: 1, maximum: 65535}
  media_srt_port: {type: integer, default: 8890, minimum: 1, maximum: 65535}
  media_signaling_base:
    type: string
    default: "http://127.0.0.1:8889"
    description: Upstream WHEP signaling base proxied by Gateway; browsers receive Gateway routes.
  media_signaling_port:
    type: integer
    default: 8889
    minimum: 1
    maximum: 65535
    description: Port MediaMTX binds its WebRTC (WHEP) listener to.
  media_api_port:
    type: integer
    default: 9997
    minimum: 1
    maximum: 65535
    description: Port of the MediaMTX control API, used only on loopback.
  media_advertise_hosts:
    type: array
    description: >-
      Hosts advertised to browsers in the WebRTC candidates. rbnx merges the
      advertise_host of every video Link here; when empty, the Gateway uses the
      default-route address.
  media_udp_port_min:
    type: integer
    default: 8200
    minimum: 1024
    maximum: 65534
    description: UDP port MediaMTX uses for WebRTC; it must be open on the robot host.
