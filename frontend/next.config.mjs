const backend = process.env.UPTAKE_BACKEND_ORIGIN ?? "http://127.0.0.1:8000";

const nextConfig = {
  async rewrites() {
    return ["intake", "auth"].map((resource) => ({
      source: `/api/${resource}/:path*`,
      destination: `${backend}/api/${resource}/:path*`,
    }));
  },
  experimental: {
    // Keep build-time type checking in process when worker stdout is unavailable.
    useTypeScriptCli: false,
  },
};

export default nextConfig;
