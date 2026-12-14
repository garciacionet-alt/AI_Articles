# Uncommon Agency in a container — for a Tiiny appliance.
#
# **Why this file exists.** Uncommon Agency is the control plane for a
# heterogeneous inference estate: local appliances, cloud providers, and
# whatever else an agent is willing to talk to. It has to be able to run
# ON one of the boxes it governs, not only on the operator's laptop.
#
# **Why it is small.** The gateway is standard-library only, on purpose:
# it is the thing that has to work on a stranger's machine, and a
# dependency is a way for it not to. So this image is Python and the
# package. No build toolchain, no compilers, no wheels to resolve.
#
# **What is NOT in here, deliberately.**
# - No credentials. Keys come in through the environment at run time.
# - No config. The mesh config is mounted, so the same image serves a
#   one-box pilot and a full estate by changing the mount, not the build.
# - No models. The image carries the gateway; the appliances carry the
#   weights. A Tiiny's NPU is the scarce resource and this does not
#   compete for it.
#
# **Build from the published tree**, not from a checkout:
#   docker build -t uncommon-agency:0.10.26 \
#     https://github.com/garciacionet-alt/AI_Articles.git#subdirectory=uncommon-agency
#
# **Run:**
#   docker run -d --name ua \
#     -p 8768:8767 \
#     -v "$PWD/config.json:/mesh/config.json:ro" \
#     -v "$PWD/state:/mesh/state" \
#     -e TIINY_API_KEY="$TIINY_API_KEY" \
#     uncommon-agency:0.10.26

# ---- the base --------------------------------------------------------------
# 3.12-alpine: a real Python with a small footprint. The gateway supports
# 3.9+; 3.12 is what the appliance images are built against, so the
# container and the host agree on the interpreter.
FROM python:3.12-alpine

# ---- hygiene ---------------------------------------------------------------
# The gateway writes to two places: the config directory it is pointed at,
# and the state directory that holds the ledger and the claims. Both are
# mounts, so nothing in the image layer is written at run time.
#
# The container does not need to be root. Running it as an unprivileged
# user means a container escape is not immediately a host compromise, and
# it means the mounted state directory can be owned by the operator.
RUN addgroup -g 10001 -S ua && adduser -u 10001 -S -G ua ua \
 && mkdir -p /mesh/state \
 && chown -R ua:ua /mesh

WORKDIR /mesh

# ---- the package -----------------------------------------------------------
# The published tree is a project directory, so pip can install it in
# place. --no-cache-dir keeps the layer honest: the image carries the
# program, not the machinery that fetched it.
#
# The dependency set is empty BY DESIGN, so this needs no network beyond
# the index lookup for the package itself. If that ever changes, the
# failure is loud here rather than mysterious on the appliance.
COPY . /src/uncommon-agency
RUN pip install --no-cache-dir /src/uncommon-agency \
 && rm -rf /src

# ---- the runtime user ------------------------------------------------------
USER ua

# ---- the health check ------------------------------------------------------
# The gateway's own health endpoint, on the gateway's own port. Using the
# product's endpoint rather than a shell command means the check proves
# the product is serving, not merely that a process exists.
#
# wget ships with busybox, which alpine has, so this needs no curl and no
# extra layer. --spider asks for headers only: a health check that
# downloads the whole body every ten seconds is noise.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD wget --quiet --spider http://127.0.0.1:8767/mesh/health || exit 1

# ---- the entry point -------------------------------------------------------
# The config path is a default, not a constant: the operator mounts their
# own config, and the container reads it from the mount. The port matches
# the health check and the published default.
#
# The gateway binds 0.0.0.0 inside the container so the published port
# reaches it; on the appliance the host firewall is what limits who can
# reach it, and the agent keys are what limits what they can do.
EXPOSE 8767
CMD ["uncommon-agency", "--host", "0.0.0.0", "--port", "8767", \
     "--config", "/mesh/config.json"]
