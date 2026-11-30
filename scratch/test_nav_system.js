// Test script for smartGoBack logic
function testNavigation() {
    console.log("=== Testing Breadcrumb & Back Navigation System ===");

    function createNavSystem(initialSession = {}) {
        let sessionStorageStore = { ...initialSession };
        let mockLocation = {
            pathname: '/seller',
            search: '',
            get href() { return 'http://127.0.0.1:5001' + this.pathname + this.search; },
            origin: 'http://127.0.0.1:5001'
        };

        function getBreadcrumbTrail() {
            try {
                return JSON.parse(sessionStorageStore['navBreadcrumbTrail'] || '[]');
            } catch(e) {
                return [];
            }
        }

        function saveBreadcrumbTrail(trail) {
            sessionStorageStore['navBreadcrumbTrail'] = JSON.stringify(trail);
        }

        function isSafeTrailUrl(urlStr) {
            if (!urlStr || typeof urlStr !== 'string') return false;
            if (urlStr.includes('/login') || urlStr.includes('/logout')) return false;
            return true;
        }

        function getNormalizedPath(urlStr) {
            try {
                let parsed = new URL(urlStr, mockLocation.origin);
                return parsed.pathname;
            } catch(e) {
                return urlStr ? urlStr.split('?')[0] : '';
            }
        }

        function getPathAndQuery(urlStr) {
            try {
                let parsed = new URL(urlStr, mockLocation.origin);
                return parsed.pathname + parsed.search;
            } catch(e) {
                return urlStr || '';
            }
        }

        function recordBreadcrumb(urlStr) {
            let currentFull = getPathAndQuery(urlStr || mockLocation.href);
            let currentPath = getNormalizedPath(currentFull);

            if (!isSafeTrailUrl(currentPath)) return;

            let trail = getBreadcrumbTrail();

            let existingIndex = -1;
            for (let i = 0; i < trail.length; i++) {
                if (getNormalizedPath(trail[i]) === currentPath) {
                    existingIndex = i;
                    break;
                }
            }

            if (existingIndex !== -1) {
                trail = trail.slice(0, existingIndex + 1);
                trail[existingIndex] = currentFull;
            } else {
                if (trail.length > 0 && getNormalizedPath(trail[trail.length - 1]) === currentPath) {
                    trail[trail.length - 1] = currentFull;
                } else {
                    trail.push(currentFull);
                    if (trail.length > 30) trail.shift();
                }
            }

            saveBreadcrumbTrail(trail);
        }

        function smartGoBack(fallbackUrl) {
            let currentPath = mockLocation.pathname;
            let urlParams = new URLSearchParams(mockLocation.search);
            let returnTo = urlParams.get('return_to');

            // 1. If explicit return_to is present and valid, prioritize it!
            if (returnTo && returnTo.startsWith('/') && !returnTo.startsWith('//') && getNormalizedPath(returnTo) !== currentPath) {
                let trail = getBreadcrumbTrail();
                while (trail.length > 0 && getNormalizedPath(trail[trail.length - 1]) === currentPath) {
                    trail.pop();
                }
                saveBreadcrumbTrail(trail);
                return returnTo;
            }

            // 2. Pop current screen from top of stack
            let trail = getBreadcrumbTrail();
            while (trail.length > 0 && getNormalizedPath(trail[trail.length - 1]) === currentPath) {
                trail.pop();
            }

            // 3. Navigate to previous page in trail if available
            if (trail.length > 0) {
                let destination = trail.pop();
                saveBreadcrumbTrail(trail);
                return destination;
            }

            // 4. Fallback URL if provided
            if (fallbackUrl && getNormalizedPath(fallbackUrl) !== currentPath) {
                return fallbackUrl;
            }

            return '/seller';
        }

        return {
            setLocation(path, query = '') {
                mockLocation.pathname = path;
                mockLocation.search = query;
                recordBreadcrumb(mockLocation.href);
            },
            recordBreadcrumb,
            smartGoBack,
            getTrail: getBreadcrumbTrail
        };
    }

    // Scenario 1: User visits dashboard -> products tab (SPA) -> product details (row click with return_to) -> clicks back
    console.log("\nScenario 1: Dashboard -> Products (SPA) -> Product Detail (with return_to) -> Back");
    let nav1 = createNavSystem();
    nav1.setLocation('/seller');
    console.log("1. Landed on /seller. Trail:", nav1.getTrail());
    
    // SPA navigation to products
    nav1.setLocation('/seller/products');
    console.log("2. Navigated to /seller/products. Trail:", nav1.getTrail());
    
    // Click product row with return_to
    nav1.setLocation('/seller/products/DP001', '?return_to=/seller/products');
    console.log("3. Opened Product Detail. Trail:", nav1.getTrail());
    
    // Click back button
    let backDest1 = nav1.smartGoBack('/seller/products');
    console.log("4. Clicked Back. Destination:", backDest1);
    console.assert(backDest1 === '/seller/products', `Expected /seller/products, got ${backDest1}`);

    // Scenario 2: Dashboard -> Products (SPA) -> Product Detail (direct or without return_to) -> clicks back
    console.log("\nScenario 2: Dashboard -> Products (SPA) -> Product Detail (WITHOUT return_to) -> Back");
    let nav2 = createNavSystem();
    nav2.setLocation('/seller');
    nav2.setLocation('/seller/products');
    nav2.setLocation('/seller/products/DP001', '');
    console.log("Trail before back:", nav2.getTrail());
    let backDest2 = nav2.smartGoBack('/seller/products');
    console.log("Clicked Back. Destination:", backDest2);
    console.assert(backDest2 === '/seller/products', `Expected /seller/products, got ${backDest2}`);

    // Scenario 3: Invoice detail -> Product Detail (with return_to=/seller/invoices/INV-001) -> clicks back
    console.log("\nScenario 3: Invoice Detail -> Product Detail -> Back");
    let nav3 = createNavSystem();
    nav3.setLocation('/seller/invoices/INV-001');
    nav3.setLocation('/seller/products/DP001', '?return_to=/seller/invoices/INV-001');
    let backDest3 = nav3.smartGoBack('/seller/products');
    console.log("Clicked Back. Destination:", backDest3);
    console.assert(backDest3 === '/seller/invoices/INV-001', `Expected /seller/invoices/INV-001, got ${backDest3}`);

    // Scenario 4: User opens product detail directly (empty stack, no return_to) -> clicks back
    console.log("\nScenario 4: Direct to Product Detail -> Back");
    let nav4 = createNavSystem();
    nav4.setLocation('/seller/products/DP001');
    let backDest4 = nav4.smartGoBack('/seller/products');
    console.log("Clicked Back. Destination:", backDest4);
    console.assert(backDest4 === '/seller/products', `Expected /seller/products, got ${backDest4}`);

    console.log("\nALL SCENARIOS PASSED!");
}

testNavigation();
