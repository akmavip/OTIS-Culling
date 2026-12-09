"""Entry point of OTIS_CULLING (source run and packaged Windows executable)."""
if __name__ == "__main__":
    import multiprocessing
    import sys
    multiprocessing.freeze_support()
    if len(sys.argv) > 1 and sys.argv[1] == "--automation":
        from otis_culling.desktop.offscreen_automation import main
        raise SystemExit(main(sys.argv[2:]))
    from otis_culling.app import main
    raise SystemExit(main())
