(() => {
    const STORAGE_KEY = "homecycle_theme_v1";
    const VALID = new Set(["light", "dark", "system"]);
    const THEME_COLORS = { light: "#f5f4ef", dark: "#121816" };

    let memoryPreference = "system";
    let storageWriteFailed = false;
    const listeners = new Set();
    const mediaQuery =
        typeof window.matchMedia === "function"
            ? window.matchMedia("(prefers-color-scheme: dark)")
            : null;

    const normalize = (value) => (VALID.has(value) ? value : "system");

    const getSystemTheme = () =>
        mediaQuery && mediaQuery.matches ? "dark" : "light";

    const getPreference = () => {
        if (!storageWriteFailed) {
            try {
                const raw = window.localStorage.getItem(STORAGE_KEY);
                const pref = normalize(raw);
                memoryPreference = pref;
                return pref;
            } catch (error) {
                return memoryPreference;
            }
        }
        return memoryPreference;
    };

    const getEffectiveTheme = (preference) => {
        const pref = normalize(
            preference === undefined ? getPreference() : preference
        );
        return pref === "system" ? getSystemTheme() : pref;
    };

    const apply = (preference) => {
        const pref = normalize(
            preference === undefined ? getPreference() : preference
        );
        const effective = pref === "system" ? getSystemTheme() : pref;
        document.documentElement.setAttribute("data-theme", effective);
        document.documentElement.setAttribute("data-theme-preference", pref);
        const meta = document.querySelector('meta[name="theme-color"]');
        if (meta) {
            meta.setAttribute(
                "content",
                effective === "dark"
                    ? THEME_COLORS.dark
                    : THEME_COLORS.light
            );
        }
        for (const callback of listeners) {
            callback({ preference: pref, effective });
        }
        return { preference: pref, effective };
    };

    const setPreference = (value) => {
        const pref = normalize(value);
        memoryPreference = pref;
        try {
            window.localStorage.setItem(STORAGE_KEY, pref);
            storageWriteFailed = false;
        } catch (error) {
            storageWriteFailed = true;
        }
        return apply(pref);
    };

    const subscribe = (callback) => {
        listeners.add(callback);
        return () => {
            listeners.delete(callback);
        };
    };

    const handleSystemChange = () => {
        if (getPreference() === "system") {
            apply("system");
        }
    };
    if (mediaQuery) {
        if (mediaQuery.addEventListener) {
            mediaQuery.addEventListener("change", handleSystemChange);
        } else if (mediaQuery.addListener) {
            mediaQuery.addListener(handleSystemChange);
        }
    }

    window.addEventListener("storage", (event) => {
        if (event.storageArea && event.storageArea !== window.localStorage) {
            return;
        }
        if (event.key === STORAGE_KEY || event.key === null) {
            storageWriteFailed = false;
            memoryPreference = normalize(event.newValue);
            apply(memoryPreference);
        }
    });

    apply();

    window.HomeCycleTheme = {
        STORAGE_KEY,
        THEME_COLORS,
        getPreference,
        setPreference,
        getEffectiveTheme,
        apply,
        subscribe,
    };
})();
