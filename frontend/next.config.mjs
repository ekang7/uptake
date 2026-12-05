const nextConfig = {
  experimental: {
    // Keep build-time type checking in process when worker stdout is unavailable.
    useTypeScriptCli: false,
  },
};

export default nextConfig;
