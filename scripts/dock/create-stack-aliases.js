ObjC.import("Foundation");

function run(argv) {
    var home = argv[0];
    var aliases = JSON.parse(argv[1]);
    var retired = JSON.parse(argv[2]);
    var files = $.NSFileManager.defaultManager;
    var changed = false;

    function checked(success, error) {
        if (!success || (typeof success === "function" && success.isNil())) {
            throw new Error(ObjC.unwrap(error[0].localizedDescription));
        }
    }

    function isAliasTo(destination, targetPath, attributes, error) {
        if (attributes.isNil() ||
            ObjC.unwrap(attributes.objectForKey($.NSFileType)) !== ObjC.unwrap($.NSFileTypeRegular)) {
            return false;
        }
        var values = destination.resourceValuesForKeysError($([$.NSURLIsAliasFileKey]), error);
        checked(values, error);
        if (!ObjC.unwrap(values.objectForKey($.NSURLIsAliasFileKey))) {
            return false;
        }
        var resolved = $.NSURL.URLByResolvingAliasFileAtURLOptionsError(
            destination, $.NSURLBookmarkResolutionWithoutUI | $.NSURLBookmarkResolutionWithoutMounting, error
        );
        return !resolved.isNil() && ObjC.unwrap(resolved.path) === targetPath;
    }

    Object.keys(retired).forEach(function (relativePath) {
        var path = home + "/" + relativePath;
        var error = Ref();
        var attributes = files.attributesOfItemAtPathError(path, error);
        if (isAliasTo($.NSURL.fileURLWithPath(path), retired[relativePath], attributes, error)) {
            checked(files.removeItemAtPathError(path, error), error);
            changed = true;
        }
    });

    Object.keys(aliases).forEach(function (relativePath) {
        var targetPath = aliases[relativePath];
        if (!files.fileExistsAtPath(targetPath)) {
            console.log("Skipping Dock alias: missing " + targetPath);
            return;
        }

        var error = Ref();
        var path = home + "/" + relativePath;
        var destination = $.NSURL.fileURLWithPath(path);
        var attributes = files.attributesOfItemAtPathError(path, error);
        if (isAliasTo(destination, targetPath, attributes, error)) {
            return;
        }

        var target = $.NSURL.fileURLWithPath(targetPath);
        var bookmark = target.bookmarkDataWithOptionsIncludingResourceValuesForKeysRelativeToURLError(
            $.NSURLBookmarkCreationSuitableForBookmarkFile, $(), $(), error
        );
        checked(bookmark, error);
        checked(files.createDirectoryAtPathWithIntermediateDirectoriesAttributesError(
            ObjC.unwrap(destination.URLByDeletingLastPathComponent.path), true, $(), error
        ), error);

        // Preserve collisions, including broken symlinks. Home Manager normally
        // removes its old store-backed links before this activation entry runs.
        if (!attributes.isNil()) {
            var stamp = new Date().toISOString().replace(/[-:]/g, "").replace("Z", "000000Z");
            var backup = path + ".pre-nix." + stamp;
            checked(files.moveItemAtPathToPathError(path, backup, error), error);
            console.log("Backed up Dock stack item to " + backup);
        }

        checked($.NSURL.writeBookmarkDataToURLOptionsError(bookmark, destination, 0, error), error);
        changed = true;
    });

    return changed ? "changed" : "unchanged";
}
